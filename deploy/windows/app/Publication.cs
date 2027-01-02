using System;
using System.IO;
using System.Security.Cryptography;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
using System.Text.RegularExpressions;
using System.Windows.Forms;

namespace SCC {
    // A user-selected target is bound to the directory and prior file observed
    // at confirmation. Write next to the destination and publish in one rename.
    internal sealed class Publication : IDisposable {
        internal readonly string Target;
        readonly string before, directory, temp;
        readonly DateTime created;
        bool written, published;
        string expectedDigest;
        long expectedLength;
        string temporaryId;
        [StructLayout(LayoutKind.Sequential)]
        struct Info {
            public uint Attributes;
            public System.Runtime.InteropServices.ComTypes.FILETIME Created, Access, Written;
            public uint Volume, High, Low, Links, IndexHigh, IndexLow;
        }
        [DllImport("kernel32.dll",SetLastError=true)]
        static extern bool GetFileInformationByHandle(SafeFileHandle h, out Info info);

        static string Identity(FileStream file) {
            Info i;
            if (!GetFileInformationByHandle(file.SafeFileHandle, out i) || i.Links != 1)
                throw new InvalidDataException();
            return i.Volume + ":" + i.IndexHigh + ":" + i.IndexLow;
        }
        SafeFileHandle pinned;
        [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
        static extern SafeFileHandle CreateFile(string path, uint access, uint share, IntPtr attr,
            uint disposition, uint flags, IntPtr template);
        static readonly Regex UnsafeName = new Regex(
            @"\A(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|\z)|[\x00-\x1f\u202a-\u202e\u2066-\u2069]",
            RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

        internal static bool ValidName(string name) {
            return !String.IsNullOrEmpty(name) && name.Length <= 200 &&
                name.IndexOfAny(Path.GetInvalidFileNameChars()) < 0 && !UnsafeName.IsMatch(name) &&
                name.Trim().TrimEnd('.') == name && name[0] != '.';
        }

        static bool Inside(string path, string parent) {
            string root = Path.GetFullPath(parent).TrimEnd('\\') + "\\";
            return path.StartsWith(root, StringComparison.OrdinalIgnoreCase);
        }

        static void Validate(string path) {
            if (path.Length > 240 || path.StartsWith(@"\\", StringComparison.Ordinal) ||
                path != Path.GetFullPath(path) || !Regex.IsMatch(path, @"\A[A-Za-z]:\\") || path.IndexOf(':', 2) != -1 ||
                !ValidName(Path.GetFileName(path)) || Inside(path, Program.Home) || Inside(path, Program.Kit) ||
                Inside(path, AppDomain.CurrentDomain.BaseDirectory) || Inside(path, Startup.Folder))
                throw new InvalidDataException();
            var volume = new DriveInfo(Path.GetPathRoot(path));
            if (volume.DriveType != DriveType.Fixed && volume.DriveType != DriveType.Removable)
                throw new InvalidDataException();
            for (var dir = Directory.GetParent(path); dir != null; dir = dir.Parent) {
                if (!dir.Exists || (dir.Attributes & FileAttributes.ReparsePoint) != 0)
                    throw new InvalidDataException();
            }
        }

        internal static string Hash(Stream stream) {
            using (var sha = SHA256.Create())
                return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
        }

        static string Stamp(string path) {
            try {
                var a = File.GetAttributes(path);
                if ((a & (FileAttributes.Directory | FileAttributes.ReparsePoint | FileAttributes.ReadOnly)) != 0)
                    throw new InvalidDataException();
                var info = new FileInfo(path);
                using (var stream = File.OpenRead(path))
                    return Identity(stream) + ":" + info.Length + ":" + info.CreationTimeUtc.Ticks + ":" + info.LastWriteTimeUtc.Ticks;
            } catch (FileNotFoundException) { return null; }
        }

        internal Publication(string path, string extension) {
            if (!String.Equals(Path.GetExtension(path), extension, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException();
            Validate(path);
            Target = path;
            before = Stamp(path);
            directory = Path.GetDirectoryName(path);
            // Keep the selected directory from being renamed while a prompt is open.
            pinned = CreateFile(directory, 0, 3, IntPtr.Zero, 3, 0x02000000, IntPtr.Zero);
            if (pinned.IsInvalid) throw new IOException();
            created = Directory.GetCreationTimeUtc(directory);
            temp = Path.Combine(directory, ".scc-" + Guid.NewGuid().ToString("N") + ".part");
        }

        internal static Publication Choose(Form owner, string name, string title) {
            if (!ValidName(name)) throw new InvalidDataException();
            var ext = Path.GetExtension(name);
            using (var save = new SaveFileDialog {
                AddExtension = true, CheckPathExists = true, ValidateNames = true,
                DefaultExt = ext.Substring(1), Title = title, Filter = "Файл SCC (*" + ext + ")|*" + ext,
                OverwritePrompt = false, RestoreDirectory = true, FileName = name, DereferenceLinks = false
            }) {
#if SCC_SYSTEM_TEST
                Lab.Choose(owner, save);
#endif
                if (save.ShowDialog(owner) != DialogResult.OK) return null;
#if SCC_SYSTEM_TEST
                Lab.VerifyChoice(save.FileName);
#endif
                var item = new Publication(save.FileName, ext);
                if (item.before != null && MessageBox.Show(owner,
                    "Файл уже существует. Заменить его?\n\n" + item.Target, title, MessageBoxButtons.YesNo,
                    MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes) { item.Dispose(); return null; }
                return item;
            }
        }

        void Recheck() {
            Validate(Target);
            if (created != Directory.GetCreationTimeUtc(directory) || before != Stamp(Target))
                throw new IOException("Destination changed");
        }

        internal void Stage(Stream input, long size, string digest) {
            Recheck();
            if (written || size < 1 || size != input.Length ||
                new DriveInfo(Path.GetPathRoot(Target)).AvailableFreeSpace < size + 65536) throw new IOException();
            using (var output = new FileStream(temp, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.None)) {
                temporaryId = Identity(output);
                expectedDigest = digest;
                expectedLength = size;
                written = true;
                input.Position = 0;
                input.CopyTo(output);
                output.Flush(true);
                output.Position = 0;
                if (output.Length != size || Hash(output) != digest) throw new InvalidDataException();
            }
        }

        internal void Commit() {
            if (!written || published) throw new InvalidOperationException();
            Recheck();
            if ((File.GetAttributes(temp) & FileAttributes.ReparsePoint) != 0) throw new InvalidDataException();
            using (var input = new FileStream(temp, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete)) {
                if (temporaryId != Identity(input) || expectedLength != input.Length || expectedDigest != Hash(input))
                    throw new InvalidDataException();
            }
            // ReplaceFile requires exclusive access to the completed replacement.
            Recheck();
            if (before == null) File.Move(temp, Target);
            else File.Replace(temp, Target, null);
            published = true;
        }

        public void Dispose() {
            try {
                if (!written || published || !File.Exists(temp)) return;
                Validate(Target);
                if (Directory.GetCreationTimeUtc(directory) == created && (File.GetAttributes(temp) & FileAttributes.ReparsePoint) == 0) {
                    using (var stream = new FileStream(temp, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete))
                        if (temporaryId == Identity(stream)) File.Delete(temp);
                }
            } finally { if (pinned != null) pinned.Dispose(); }
        }
    }
}
