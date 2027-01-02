using Microsoft.Win32;
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

internal static class Setup {
    const string Key = @"Software\SCC\DesktopPreview";
    const string Client = @"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}";
    const string Inventory = "SCC.files";
    const string ProductFolder = "SCC Desktop Preview";
    internal static string Local { get { return Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData); } }
    internal static string Root { get { return Path.Combine(Local, "Programs", ProductFolder); } }
    static string Link { get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "SCC Preview.lnk"); } }
    static string Host { get { return Path.Combine(Root, "SCC.exe"); } }

    [DllImport("msi.dll", CharSet = CharSet.Unicode)]
    static extern int MsiQueryProductState(string product);

    static string Hash(Stream stream) {
        using (var hash = SHA256.Create())
            return BitConverter.ToString(hash.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
    }

    static void Check(Stream stream, string expected) {
        if (Hash(stream) != expected) throw new InvalidDataException();
    }

    static void Resource(string name, string expected, string file) {
        using (var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(name)) {
            if (stream == null) throw new InvalidDataException();
            if (file == null) {
                Check(stream, expected);
                return;
            }
            using (var output = new FileStream(file, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.None)) {
                stream.CopyTo(output);
                output.Position = 0;
                Check(output, expected);
            }
        }
    }

    internal static bool RuntimeAvailable() {
        foreach (var hive in new[] { RegistryHive.LocalMachine, RegistryHive.CurrentUser })
        using (var root = RegistryKey.OpenBaseKey(hive, RegistryView.Registry32))
        using (var key = root.OpenSubKey(Client)) {
            Version version;
            if (key != null && Version.TryParse(key.GetValue("pv") as string, out version)
                && version > new Version(0, 0, 0, 0)) return true;
        }
        return false;
    }

    // Treat access errors as conflicts. File.Exists alone hides those errors.
    static bool Present(string path, bool directory) {
        try {
            var flags = File.GetAttributes(path);
            if ((flags & FileAttributes.ReparsePoint) != 0 ||
                ((flags & FileAttributes.Directory) != 0) != directory) throw new IOException();
            return true;
        } catch (FileNotFoundException) { return false; }
          catch (DirectoryNotFoundException) { return false; }
    }

    static void Parents(string path) {
        for (var dir = new DirectoryInfo(path); dir != null; dir = dir.Parent)
            Present(dir.FullName, true);
    }

    static bool OwnLink() {
        if (!Present(Link, false)) return false;
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell", true));
        dynamic shortcut = shell.CreateShortcut(Link);
        if (!String.Equals((string)shortcut.TargetPath, Host, StringComparison.OrdinalIgnoreCase)
            || !String.IsNullOrEmpty((string)shortcut.Arguments)) throw new InvalidDataException();
        return true;
    }

    static void Tree(string path, HashSet<string> files) {
        foreach (string child in Directory.EnumerateFileSystemEntries(path)) {
            var attrs = File.GetAttributes(child);
            if ((attrs & FileAttributes.ReparsePoint) != 0) throw new InvalidDataException();
            if ((attrs & FileAttributes.Directory) != 0) Tree(child, files);
            else if (!files.Remove(child)) throw new InvalidDataException();
        }
    }

    static void CheckFiles(string expected) {
        string inventory = Path.Combine(Root, Inventory);
        if (!Present(inventory, false)) throw new InvalidDataException();
        var files = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {inventory};
        using (var stream = File.OpenRead(inventory)) {
            Check(stream, expected);
            stream.Position = 0;
            using (var reader = new StreamReader(stream, Encoding.ASCII)) {
                string line;
                while ((line = reader.ReadLine()) != null) {
                    if (line.Length < 66 || line[64] != ' ') throw new InvalidDataException();
                    string path = Path.GetFullPath(Path.Combine(Root, line.Substring(65)));
                    if (!path.StartsWith(Root + "\\", StringComparison.OrdinalIgnoreCase)
                        || !files.Add(path)) throw new InvalidDataException();
                }
            }
        }
        if (!files.Contains(Host)) throw new InvalidDataException();
        Tree(Root, files);
        if (files.Count != 0) throw new InvalidDataException();
        // Inspect directories before opening the files they contain.
        using (var stream = File.OpenRead(inventory)) {
            Check(stream, expected);
            stream.Position = 0;
            using (var reader = new StreamReader(stream, Encoding.ASCII)) {
                string line;
                while ((line = reader.ReadLine()) != null)
                    using (var f = File.OpenRead(Path.Combine(Root, line.Substring(65))))
                        Check(f, line.Substring(0, 64));
            }
        }
    }

    static void State(bool installed) {
        if (String.IsNullOrEmpty(Local) || !Path.IsPathRooted(Link)) throw new IOException();
        Parents(Root);
        Parents(Path.GetDirectoryName(Link));
        bool link = OwnLink();
        using (var key = Registry.CurrentUser.OpenSubKey(Key)) {
            if (key == null || key.GetValue("Product") == null) {
                // Windows may keep an empty program directory after removal.
                if (installed || link || (Present(Root, true) &&
                    Directory.EnumerateFileSystemEntries(Root).Any())) throw new IOException();
                return;
            }
            string product = key.GetValue("Product") as string;
            string hash = key.GetValue("Inventory") as string;
            Version prior;
            Guid code;
            if (!Guid.TryParseExact(product, "B", out code) || MsiQueryProductState(product) != 5 ||
                !Version.TryParse(key.GetValue("Version") as string, out prior) || hash == null)
                throw new IOException();
            if (installed) {
                if (!link || product != Config.Product || hash != Config.Inventory ||
                    prior != new Version(Config.Version)) throw new IOException();
            } else if (prior >= new Version(Config.Version)) {
                throw new InvalidOperationException("Уже установлена эта или более новая версия SCC Preview.");
            }
            CheckFiles(hash);
        }
    }

    static void Run(string file, string hash, bool runtime) {
        using (var guard = File.OpenRead(file)) {
            Check(guard, hash);
            var info = new ProcessStartInfo {
                FileName = runtime ? file : Path.Combine(Environment.SystemDirectory, "msiexec.exe"),
                Arguments = runtime ? "/silent /install" : "/i \"" + file + "\" /qn /norestart",
                UseShellExecute = false, CreateNoWindow = true,
                WorkingDirectory = Environment.SystemDirectory
            };
            using (var process = Process.Start(info)) {
                process.WaitForExit();
                if (process.ExitCode == 3010)
                    throw new InvalidOperationException("Для завершения нужна перезагрузка Windows. Сохраните работу и перезагрузите компьютер.");
                if (process.ExitCode != 0)
                    throw new InvalidOperationException((runtime ? "WebView2" : "Windows Installer") +
                        " вернул код " + process.ExitCode + ". Установка SCC не подтверждена.");
            }
        }
    }

    static string ReadMarker(string path, int limit, string hash = null) {
        if (!Present(path, false)) throw new InvalidDataException();
        using (var stream = File.OpenRead(path)) {
            if (stream.Length > limit) throw new InvalidDataException();
            if (hash != null) {
                Check(stream, hash);
                stream.Position = 0;
            }
            using (var reader = new StreamReader(stream, new UTF8Encoding(false, true), false))
                return reader.ReadToEnd();
        }
    }

    static void CheckUpdate(string home) {
        string path = Path.Combine(home, "update.json");
        if (!Present(path, false)) return;
        var json = new JavaScriptSerializer { MaxJsonLength = 16 << 20, RecursionLimit = 12 };
        var record = json.DeserializeObject(ReadMarker(path, 4096)) as Dictionary<string, object>;
        if (record == null) throw new InvalidDataException();
        if (record.Count == 0) return;
        object active, result, accepted;
        if (!record.TryGetValue("active", out active) || !record.TryGetValue("result", out result))
            throw new InvalidDataException();
        if ((string)result == "rolled_back" && record.Count == 2) {
            if (active == null) return;
        } else if ((string)result != "updated" || record.Count != 3 ||
            !record.TryGetValue("accepted", out accepted) ||
            !Regex.IsMatch((string)accepted, @"\A[a-f0-9]{32}\z")) {
            throw new InvalidDataException();
        }
        // The launcher will keep routing to this core after an MSI upgrade.
        // Its normal signature and inventory checks still run at startup.
        string id = (string)active;
        if (!Regex.IsMatch(id, @"\A[a-f0-9]{64}\z") || String.IsNullOrEmpty(Config.Publisher))
            throw new InvalidDataException();
        string root = Path.Combine(home, "release-" + id);
        Parents(root);
        var manifest = (Dictionary<string, object>)json.DeserializeObject(
            ReadMarker(Path.Combine(root, "manifest.json"), 16 << 20, id));
        var updates = (Dictionary<string, object>)manifest["updates"];
        var versions = (Dictionary<string, object>)manifest["versions"];
        if ((string)updates["publisher"] != Config.Publisher ||
            ((string)versions["postgres"]).Split(' ').Last().Split('.')[0] != Config.PostgresMajor)
            throw new InvalidDataException();
    }

    internal static FileStream LockProfile(string home) {
        Parents(home);
        string marker = Path.Combine(home, "instance.lock");
        FileStream guard = null;
        try {
            if (Present(marker, false))
                guard = File.Open(marker, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
            foreach (string name in new[] {"recovery.json", "removal-pending.json", "incoming.sccmove"})
                if (Present(Path.Combine(home, name), false)) throw new InvalidDataException();
            string role = Path.Combine(home, "role");
            string current = Present(role, false) ? ReadMarker(role, 64) : null;
            if (current == "receiving" || (current != "retired" &&
                Present(Path.Combine(home, "outgoing.sccmove"), false))) throw new InvalidDataException();
            CheckUpdate(home);
            return guard;
        } catch (Exception) {
            if (guard != null) guard.Dispose();
            throw new InvalidOperationException("Не удалось подтвердить готовность профиля. Откройте прежний SCC, завершите обслуживание и закройте приложение через меню рядом с часами.");
        }
    }

    internal static void Install(bool consent, Action<string> stage) {
        string home = Path.Combine(Local, "SCC Preview A45");
        string scope = WindowsIdentity.GetCurrent().User.Value + "|" + Path.GetFullPath(home).ToUpperInvariant();
        string name;
        using (var hash = SHA256.Create())
            name = @"Local\SCC-" + BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(scope)));
        bool created;
        using (var mutex = new Mutex(true, name, out created)) {
            if (!created) throw new InvalidOperationException("Полностью закройте SCC через меню значка в трее и повторите установку.");
            try {
                using (LockProfile(home)) InstallLocked(consent, stage);
            } finally { mutex.ReleaseMutex(); }
        }
    }

    static void InstallLocked(bool consent, Action<string> stage) {
        State(false);
        string temp = Path.Combine(Path.GetTempPath(), "SCC-" + Guid.NewGuid().ToString("N"));
        Parents(temp);
        Directory.CreateDirectory(temp);
        string runtime = Path.Combine(temp, "WebView.exe");
        string msi = Path.Combine(temp, "Desktop.msi");
        try {
            Parents(temp);
            Resource("Desktop.msi", Config.PackageHash, msi);
            if (!RuntimeAvailable()) {
                if (!consent || new WindowsPrincipal(WindowsIdentity.GetCurrent()).IsInRole(WindowsBuiltInRole.Administrator))
                    throw new InvalidOperationException("Для установки WebView2 откройте установщик от обычного пользователя.");
                stage("Устанавливаем Microsoft Edge WebView2…");
                Resource("WebView.exe", Config.RuntimeHash, runtime);
                Run(runtime, Config.RuntimeHash, true);
                if (!RuntimeAvailable()) throw new IOException();
            }
            stage("Устанавливаем приложение и ярлык в меню «Пуск»…");
            Run(msi, Config.PackageHash, false);
            stage("Проверяем файлы, системную регистрацию и ярлык…");
            State(true);
        } finally {
            try {
                File.Delete(runtime);
                File.Delete(msi);
                Directory.Delete(temp);
            } catch (IOException) { }
              catch (UnauthorizedAccessException) { }
        }
    }

    internal static void Launch() {
        State(true);
        using (Process.Start(new ProcessStartInfo(Host) { UseShellExecute = false, WorkingDirectory = Root })) { }
    }

    [STAThread]
    static int Main(string[] args) {
        try {
            if (args.Length == 1 && args[0] == "--verify") {
                Resource("Desktop.msi", Config.PackageHash, null);
                Resource("WebView.exe", Config.RuntimeHash, null);
                return 0;
            }
            if (args.Length != 0) return 2;
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            using (var window = new SetupWindow()) {
                Application.Run(window);
                return window.Result;
            }
        } catch (Exception) {
            if (args.Length == 0) MessageBox.Show("Установщик SCC не удалось открыть.", "SCC Preview");
            return 1;
        }
    }
}


internal sealed class SetupWindow : Form {
    readonly Label status;
    readonly Button action;
    readonly Button cancel;
    readonly ProgressBar progress;
    readonly bool needsRuntime;
    bool busy;
    internal int Result = 2;

    void Caption(string text, int y, int height, float size, Color color, bool bold) {
        Controls.Add(new Label {
            Location = new Point(32, y), Size = new Size(480, height), Text = text,
            Font = new Font("Segoe UI", size, bold ? FontStyle.Bold : FontStyle.Regular),
            ForeColor = color, UseMnemonic = false
        });
    }

    internal SetupWindow() {
        Text = "Установка SCC Preview";
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        Font = new Font("Segoe UI", 10);
        AutoScaleDimensions = new SizeF(96, 96);
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(548, 442);
        BackColor = Color.White;
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        needsRuntime = !Setup.RuntimeAvailable();
        Color ink = Color.FromArgb(21, 41, 65);
        Color blue = Color.FromArgb(15, 91, 159);
        Caption("SCC   /   WINDOWS  x64     •     " + Config.Version, 26, 24, 9, blue, true);
        Caption("Syncthing Control Center", 53, 46, 22, ink, true);
        Caption("Тестовая версия без цифровой подписи SCC", 106, 28, 11, Color.FromArgb(155, 73, 4), true);
        Caption("Приложение появится в меню «Пуск» как SCC Preview. Профиль и файлы тестовой версии сохранятся отдельно. Автозапуск выключен.",
            146, 66, 10.5f, ink, false);
        Caption(needsRuntime ?
            "Установим Microsoft Edge WebView2 из комплекта. Эта среда останется в Windows после удаления SCC." :
            "Microsoft Edge WebView2 уже доступен. Интернет для установки SCC не требуется.",
            218, 59, 10.5f, ink, false);
        status = new Label { Location = new Point(32, 282), Size = new Size(481, 66), ForeColor = ink,
            Text = "Перед обновлением завершите работу SCC через меню значка рядом с часами." };
        progress = new ProgressBar { Location = new Point(34, 349), Size = new Size(480, 4),
            Visible = false, Style = ProgressBarStyle.Marquee };
        cancel = new Button { Text = "Отмена", Location = new Point(177, 374), Size = new Size(118, 42), TabIndex = 1 };
        action = new Button { Text = needsRuntime ? "Установить с WebView2" : "Установить SCC",
            Location = new Point(307, 374), Size = new Size(207, 42), BackColor = blue,
            ForeColor = Color.White, FlatStyle = FlatStyle.Flat, TabIndex = 0 };
        action.FlatAppearance.BorderSize = 0;
        Controls.AddRange(new Control[] { status, progress, cancel, action });
        CancelButton = cancel;
        cancel.Click += delegate { Close(); };
        action.Click += Accept;
        FormClosing += delegate(object sender, FormClosingEventArgs e) { e.Cancel = busy; };
    }

    async void Accept(object sender, EventArgs e) {
        if (busy) return;
        busy = true;
        action.Enabled = cancel.Enabled = false;
        progress.Visible = true;
        bool launch = Result == 0;
        try {
            if (launch) {
                Setup.Launch();
            } else {
                status.Text = "Проверяем комплект и предыдущую установку…";
                await Task.Run(() => Setup.Install(needsRuntime, text =>
                    BeginInvoke(new Action(() => status.Text = text))));
                Result = 0;
                status.Text = "Установка проверена. Открыть SCC можно сейчас или позже из меню «Пуск».";
                action.Text = "Открыть SCC";
                cancel.Text = "Готово";
            }
        } catch (Exception error) {
            if (!launch) Result = 1;
            status.ForeColor = Color.FromArgb(156, 49, 37);
            status.Text = error is InvalidOperationException ? error.Message :
                "Не удалось подтвердить " + (launch ? "запуск." : "установку.") +
                " Проверьте права, свободное место и содержимое папки SCC Desktop Preview.";
            action.Visible = false;
            cancel.Text = "Закрыть";
            launch = false;
        } finally {
            busy = false;
            progress.Visible = false;
            action.Enabled = cancel.Enabled = true;
        }
        if (launch) Close();
    }
}
