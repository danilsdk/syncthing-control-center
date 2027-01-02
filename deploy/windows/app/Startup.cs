using System;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Windows.Forms;

namespace SCC {
    internal enum Registration { None, Legacy, Installed, Conflict }

    internal static class Startup {
        internal static string Folder {
            get {
#if SCC_LAB || SCC_PREVIEW
                return Path.Combine(Program.Home, "lab-startup");
#else
                string path = Environment.GetFolderPath(Environment.SpecialFolder.Startup);
                if (String.IsNullOrEmpty(path)) throw new DirectoryNotFoundException();
                return path;
#endif
            }
        }
        internal static string Link { get { return Path.Combine(Folder, "Syncthing Control Center.lnk"); } }
        internal static string Legacy { get { return Path.ChangeExtension(Link, ".cmd"); } }
        static string Stamp { get { return Path.Combine(Program.Home, "window-v1", "startup.sha256"); } }

        internal static void SafeDirectory(string path) {
            var directory = new DirectoryInfo(path);
            for (var d = directory; d != null; d = d.Parent) {
                try {
                    if ((File.GetAttributes(d.FullName) & FileAttributes.ReparsePoint) != 0)
                        throw new InvalidDataException();
                } catch (DirectoryNotFoundException) {} catch (FileNotFoundException) {}
            }
            directory.Create();
        }

        static bool Exists(string path) {
            try {
                var attributes = File.GetAttributes(path);
                if ((attributes & (FileAttributes.Directory | FileAttributes.ReparsePoint)) != 0 ||
                    new FileInfo(path).Length > 65536) throw new InvalidDataException();
                return true;
            } catch (FileNotFoundException) { return false; }
              catch (DirectoryNotFoundException) { return false; }
        }

        static string Digest(string path) {
            using (var hash = SHA256.Create()) {
                var prefix = Encoding.UTF8.GetBytes(Application.ExecutablePath + "\n" + Program.Home + "\n");
                hash.TransformBlock(prefix, 0, prefix.Length, prefix, 0);
                byte[] bytes = File.ReadAllBytes(path);
                hash.TransformFinalBlock(bytes, 0, bytes.Length);
                return Convert.ToBase64String(hash.Hash);
            }
        }

        internal static string Previous(bool desktop) {
            string line = "\"" + Path.Combine(Program.Kit, @"python\pythonw.exe") +
                "\" -I -B -S \"" + Path.Combine(Program.Kit, "launcher.py") + "\" --background";
            return "@echo off\r\nchcp 65001 >nul\r\nstart \"\" " +
                line.Replace("%", "%%") + (desktop ? " --desktop" : "") + "\r\n";
        }

        static bool OwnCommand(string path) {
            string data = Encoding.UTF8.GetString(File.ReadAllBytes(path));
            return data == Previous(false) || data == Previous(true);
        }

        internal static Registration Inspect() {
            if (Exists(Legacy)) return !Exists(Link) && OwnCommand(Legacy)
                ? Registration.Legacy : Registration.Conflict;
            if (!Exists(Link)) return Registration.None;
            return Exists(Stamp) && File.ReadAllText(Stamp) == Digest(Link)
                ? Registration.Installed : Registration.Conflict;
        }

        // Move to an unguessable adjacent name and compare again before deletion.
        // Never delete a replacement or restore on top of a competing registration.
        static void Retire(string path, Func<string,bool> check) {
            string parked = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
            File.Move(path, parked);
            try {
                if (!Exists(parked) || !check(parked)) throw new IOException();
                File.Delete(parked);
            } catch {
                if (!File.Exists(path) && File.Exists(parked)) File.Move(parked, path);
                throw;
            }
        }

        internal static void Change(Registration expected) {
            SafeDirectory(Folder);
            SafeDirectory(Path.GetDirectoryName(Stamp));
            if (Inspect() != expected || expected == Registration.Conflict) throw new IOException();
            if (expected == Registration.Installed) {
                string prior = File.ReadAllText(Stamp);
                Retire(Link, p => Digest(p) == prior);
                File.Delete(Stamp);
                return;
            }
            string stage = Path.Combine(Path.GetDirectoryName(Stamp), "link-" + Guid.NewGuid().ToString("N") + ".lnk");
            try {
                CreateShortcut(stage);
                string mark = Digest(stage);
                if (Inspect() != expected) throw new IOException();
                // Only write metadata in this SCC profile. Moving the shortcut
                // without replacement prevents clobbering a new startup entry.
                if (Exists(Stamp)) File.Delete(Stamp);
                using (var stream = new FileStream(Stamp, FileMode.CreateNew, FileAccess.Write, FileShare.None)) {
                    byte[] data = Encoding.ASCII.GetBytes(mark);
                    stream.Write(data, 0, data.Length);
                    stream.Flush(true);
                }
                File.Move(stage, Link);
                try {
                    if (expected == Registration.Legacy) Retire(Legacy, OwnCommand);
                    if (Inspect() != Registration.Installed) throw new IOException();
                } catch {
                    if (Exists(Link) && Digest(Link) == mark) Retire(Link, p => Digest(p) == mark);
                    throw;
                }
            } finally { if (File.Exists(stage)) File.Delete(stage); }
        }

        static void CreateShortcut(string path) {
            Type shellType = Type.GetTypeFromProgID("WScript.Shell", true);
            object shell = Activator.CreateInstance(shellType);
            try {
                var link = shellType.InvokeMember("CreateShortcut", BindingFlags.InvokeMethod, null, shell, new object[]{path});
                try {
                    var type = link.GetType();
                    type.InvokeMember("TargetPath", BindingFlags.SetProperty, null, link, new object[]{Application.ExecutablePath});
                    type.InvokeMember("Arguments", BindingFlags.SetProperty, null, link, new object[]{"--background"});
                    type.InvokeMember("WorkingDirectory", BindingFlags.SetProperty, null, link, new object[]{AppDomain.CurrentDomain.BaseDirectory});
                    type.InvokeMember("Save", BindingFlags.InvokeMethod, null, link, null);
                } finally { Marshal.FinalReleaseComObject(link); }
            } finally { Marshal.FinalReleaseComObject(shell); }
        }
    }
}
