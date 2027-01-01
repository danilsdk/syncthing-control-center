// Only used by the desktop files test in an isolated -Lab build.
using System;
using System.Diagnostics;
using System.IO;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using Microsoft.Web.WebView2.Core;

namespace SCC {
    internal static class Lab {
        static string root, stage, password;
        static Guid folder, version;
        static bool started;
        internal static int Result = 1;

        internal static bool Configure(string[] args) {
            if (args.Length != 3) return false;
            root = Path.GetFullPath(args[1]);
            stage = args[2];
            Program.Kit = Path.GetFullPath(args[0]);
            Program.Home = Path.Combine(root, "center");
            Program.Background = stage == "peer";
            if (Path.GetDirectoryName(root) != Path.GetTempPath().TrimEnd('\\') ||
                !Regex.IsMatch(Path.GetFileName(root), stage == "peer" ?
                    @"\Ascc-peer-test-[a-f0-9]{32}\z" : @"\Ascc-consent-files-[a-f0-9]{24}\z") ||
                !Regex.IsMatch(stage, @"\A(import|pending|resume|matched|archive|changed|offline|peer)\z") ||
                (File.GetAttributes(root) & FileAttributes.ReparsePoint) != 0 ||
                (File.GetAttributes(Program.Home) & FileAttributes.ReparsePoint) != 0 ||
                !File.Exists(Path.Combine(Program.Home, "desktop.json")) ||
                !File.Exists(Path.Combine(root, "lab"))) return false;
            using (var input = new StreamReader(Console.OpenStandardInput())) {
                password = input.ReadLine() ?? "";
                return Regex.IsMatch(password, @"\A[A-Za-z0-9_-]{36}\z") &&
                    Guid.TryParseExact(input.ReadLine(), "D", out folder) &&
                    Guid.TryParseExact(input.ReadLine(), "D", out version);
            }
        }

        internal static void Record(string step) {
            File.AppendAllText(Path.Combine(root, "steps"), stage + " " + step + "\n");
        }

        internal static async void Shown(MainWindow window) {
            await Task.Delay(stage == "import" || stage == "pending" || stage == "peer" ? 205000 : 75000);
            if (!window.IsDisposed) { Record("timeout"); window.Close(); }
        }

        static async Task Until(CoreWebView2 core, string code, string step, int limit) {
            var elapsed = Stopwatch.StartNew();
            while (elapsed.ElapsedMilliseconds < limit) {
                if (await core.ExecuteScriptAsync("(()=>{" + code + "})()") == "true") {
                    Record(step);
                    return;
                }
                await Task.Delay(150);
            }
            Record("timeout-" + step);
            throw new TimeoutException();
        }

        static Task Click(CoreWebView2 core, string label, string step, int limit = 15000) {
            return Until(core, @"const button = [...document.querySelectorAll('.local-import button')]
                .find(b => b.innerText.trim() === '" + label + @"');
                if (!button || button.disabled) return false;
                button.click(); return true;", step, limit);
        }

        static Task PeerButton(CoreWebView2 core, string label, string step) {
            return Until(core, @"const el = [...document.querySelectorAll('.peer-files button')]
                .find(b=>b.innerText.trim()==='" + label + @"');
                if (!el || el.disabled) return false;
                el.click(); return true;", step, 35000);
        }

        static Task PeerText(CoreWebView2 core, string label, string step) {
            return Until(core, "return document.querySelector('.peer-files')?.innerText.includes('" +
                label + "');", step, 40000);
        }

        static async Task Peer(CoreWebView2 core) {
            await PeerButton(core, "Проверить источник", "list");
            await PeerButton(core, "Отправить файл на устройство", "pick");
            await PeerText(core, "Пример.txt", "preview");
            await PeerButton(core, "Запросить согласие", "request");
            await PeerText(core, "записан и прочитан", "written");
            await PeerButton(core, "Готово", "done");
            await PeerButton(core, "Проверить источник", "files");
            await Until(core, @"const file = document.querySelector('.peer-files option');
                if (file?.textContent.includes('Пример.txt')) return true;
                const refresh = [...document.querySelectorAll('.peer-files button')]
                    .find(b=>b.textContent==='Обновить список');
                if (refresh && !refresh.disabled && Date.now() - (window.lastRefresh || 0)>2000) {
                    window.lastRefresh=Date.now(); refresh.click();
                }
                return false;", "fresh-inventory", 65000);
            await PeerButton(core, "Получить копию в другую папку", "cancel-dialog");
            await PeerText(core, "Выбор отменён", "cancelled");
            await PeerButton(core, "Получить копию в другую папку", "download");
            await PeerText(core, "download-demo", "directory");
            await PeerButton(core, "Запросить согласие", "accept");
            await PeerText(core, "Копия сохранена", "saved");
            await core.ExecuteScriptAsync("location.reload();");
            await PeerText(core, "Копия сохранена", "restored");
            Record("passed");
        }

        static async Task Import(CoreWebView2 core) {
            await Click(core, "Добавить файл", "pick", 30000);
            if (File.Exists(Path.Combine(root, "native-picker"))) {
                await Until(core, @"const item=document.querySelector('.local-import');
                    return item?.innerText.includes('Выбор отменён.') && !item.querySelector('input[type=checkbox]');",
                    "dialog-cancelled", 24000);
                if (File.Exists(Path.Combine(Program.Home, "share-demo", "desktop-check.txt")))
                    throw new InvalidDataException();
                await Click(core, "Добавить файл", "dialog-pick");
            }
            string review = @"const box = document.querySelector('.local-import input[type=checkbox]');
                const button = [...document.querySelectorAll('.local-import button')]
                    .find(b => b.innerText.trim() === 'Подтвердить запись');
                if (!box || box.checked || !button?.disabled ||
                    !document.querySelector('.local-import').innerText.includes('desktop-check.txt'))
                    return false;";
            await Until(core, review + "return true;", "review", 12000);
            await Click(core, "Отменить", "cancel");
            await Until(core, @"return document.querySelector('.local-import')?.innerText
                .includes('Добавление отменено.');", "cancelled", 12000);
            if (File.Exists(Path.Combine(Program.Home, "share-demo", "desktop-check.txt")))
                throw new InvalidDataException();
            await Click(core, "Добавить файл", "new-pick");
            await Until(core, review + "box.click(); return true;", "consent", 12000);
            await Click(core, "Подтвердить запись", "publish");
            await Until(core, @"return document.querySelector('.local-import')?.innerText
                .includes('Добавлено здесь · desktop-check.txt');", "local", 20000);
            if (stage == "pending") return;
            await Click(core, "Открыть проверку копий", "history", 90000);
        }

        internal static async void Ready(MainWindow window, CoreWebView2 core, Channel active) {
            if (started) return;
            started = true;
            try {
                await Until(core, @"const form = document.querySelector('#root form');
                    if (!form || !form.querySelector('input[name=password]')) return false;
                    function fill(name, value) {
                        const input = form.elements.namedItem(name);
                        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, value);
                        input.dispatchEvent(new Event('input', {bubbles:true}));
                    }
                    fill('username', 'admin');
                    fill('password', '" + password + @"');
                    form.requestSubmit(); return true;", "login", 20000);
                password = null;
                await Until(core, @"return !!document.querySelector('#root .mast nav') &&
                    document.body.innerText.includes('admin');", "owner", 15000);
                bool startImport = stage == "import" || stage == "pending";
                string suffix = startImport || stage == "resume" || stage == "peer" ? "" : "?version=" + version;
                await core.ExecuteScriptAsync("location.hash='#/files/" + folder + suffix + "';");
                if (stage == "peer") {
                    await Peer(core);
                    Result = 0;
                    return;
                }
                if (startImport) await Import(core);
                if (stage == "pending") {
                    if (File.Exists(Path.Combine(root, "device", "share-demo", "desktop-check.txt")))
                        throw new InvalidDataException();
                    Record("pending");
                    Result = 0;
                    return;
                }
                if (stage == "resume") {
                    await Until(core, @"return document.querySelector('.local-import')?.innerText
                        .includes('Добавлено здесь · desktop-check.txt') &&
                        !document.querySelector('.local-import input[type=checkbox]');", "receipt", 15000);
                    await Until(core, @"return document.querySelector('.local-import')?.innerText
                        .includes('Содержимое совпало на обоих устройствах.');", "independent", 45000);
                    await Click(core, "Открыть проверку копий", "history");
                }
                string condition = stage == "archive" ?
                    @"return !checks && document.querySelector('.file-copy')?.innerText
                        .includes('Содержимое архивной версии недоступно');" :
                    stage == "offline" ?
                    @"return checks?.innerText.includes('Ждём устройство') &&
                        checks.innerText.includes('Последнее совпадение') &&
                        !checks.innerText.includes('Сверено копий · 2');" :
                    @"return checks?.innerText.includes('Сверено копий · 2') &&
                        [...checks.querySelectorAll('li span')].filter(s => s.innerText === 'Содержимое совпало').length === 2;";
                await Until(core, @"if (!document.querySelector('.desktop-files.file-scope')?.innerText
                        .includes('Участники и права') || document.querySelector('input[type=file], a[download]'))
                        return false;
                    const checks = document.querySelector('.desktop-files.copy-readiness');
                    " + condition, "verified", stage == "import" ? 60000 : 30000);
                Result = 0;
            } catch (Exception ex) { Record(ex.GetType().Name); }
            finally { window.Close(); }
        }
    }
}
