// -Lab only. Both real WebView2 windows talk to disposable desktop runtimes.
using System;
using System.Diagnostics;
using System.IO;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using Microsoft.Web.WebView2.Core;

namespace SCC {
    internal static class Lab {
        static string root, role, password;
        static bool started;
        internal static int Result = 1;

        internal static bool Configure(string[] args) {
            if (args.Length != 3 || (args[2] != "center" && args[2] != "device")) return false;
            root = Path.GetFullPath(args[1]);
            role = args[2];
            Program.Kit = Path.GetFullPath(args[0]);
            Program.Home = Path.Combine(root, role);
            Program.Background = true;
            if (Path.GetDirectoryName(root) != Path.GetTempPath().TrimEnd('\\') ||
                !Regex.IsMatch(Path.GetFileName(root), @"\Ascc-peer-test-[a-f0-9]{32}\z") ||
                (File.GetAttributes(root) & FileAttributes.ReparsePoint) != 0 ||
                (File.GetAttributes(Program.Home) & FileAttributes.ReparsePoint) != 0 ||
                !File.Exists(Path.Combine(Program.Home, "desktop.json")) ||
                !File.Exists(Path.Combine(root, "lab"))) return false;
            if (role == "device") return true;
            using (var input = new StreamReader(Console.OpenStandardInput())) {
                password = input.ReadLine() ?? "";
                return Regex.IsMatch(password, @"\A[A-Za-z0-9_-]{36}\z");
            }
        }

        internal static void Record(string step) {
            File.AppendAllText(Path.Combine(root, role + ".steps"), step + "\n");
        }

        internal static async void Shown(MainWindow window) {
            await Task.Delay(170000);
            if (!window.IsDisposed) { Record("timeout"); window.Close(); }
        }

        static async Task Until(CoreWebView2 core, string code, string step, int limit = 35000) {
            var elapsed = Stopwatch.StartNew();
            while (elapsed.ElapsedMilliseconds < limit) {
                if (await core.ExecuteScriptAsync("(()=>{" + code + "})()") == "true") {
                    Record(step);
                    return;
                }
                await Task.Delay(240);
            }
            Record("timeout-" + step);
            throw new TimeoutException();
        }

        static Task Click(CoreWebView2 core, string text, string step, int limit = 35000) {
            return Until(core, @"const el = [...document.querySelectorAll(
                '#controlled-folders button, #peer-content button')]
                .find(b=>b.textContent.startsWith('" + text + @"') && b.getClientRects().length);
                if (!el || el.disabled) return false;
                el.click(); return true;", step, limit);
        }

        static Task Has(CoreWebView2 core, string text, string step) {
            return Until(core, "return document.getElementById('peer-content')?.innerText.includes('" +
                text + "');", step);
        }

        static async Task Center(CoreWebView2 core, Channel active) {
            await Until(core, "return !!document.querySelector('#root form');", "home");
            core.Navigate(active.Origin + "/setup/");
            await Until(core, @"const btn=document.querySelector('[data-lan=login]');
                if (!btn || btn.hidden || !btn.getClientRects().length) return false;
                btn.click(); return true;", "login-start");
            await Until(core, @"const form = document.getElementById('auth');
                if (!form || form.hidden) return false;
                document.getElementById('auth-login').value='owner';
                document.getElementById('auth-password').value='" + password + @"';
                form.requestSubmit(); return true;", "login");
            password = null;
            await Click(core, "Разовая передача ·", "choose");
            await Click(core, "Отправить файл на устройство", "send");
            await Has(core, "Пример.txt", "preview");
            await Click(core, "Запросить разовую передачу", "offer");
            await Has(core, "записан и прочитан", "readback");
            await Click(core, "Готово", "done");
            await Until(core, "return document.getElementById('peer-transfer')?.hidden;", "dismissed");
            await Click(core, "Разовая передача ·", "copies");
            await Has(core, "Обновить список", "list");
            await Until(core, @"const file = document.querySelector('#peer-content option');
                if (file?.textContent.includes('Пример.txt')) return true;
                const refresh = [...document.querySelectorAll('#peer-content button')]
                    .find(b=>b.textContent==='Обновить список');
                if (refresh && Date.now() - (window.lastRefresh || 0)>2000) {
                    window.lastRefresh=Date.now(); refresh.click();
                }
                return false;", "fresh-inventory", 65000);
            await Click(core, "Получить копию в другую папку", "fetch");
            await Click(core, "Запросить разовую передачу", "request");
            await Has(core, "сохранил файл и проверил содержимое", "saved");
        }

        internal static async void Ready(MainWindow window, CoreWebView2 core, Channel active) {
            if (started) return;
            started = true;
            try {
                if (role == "center") {
                    await Center(core, active);
                } else {
                    await Has(core, "Пример.txt", "offer");
                    await Click(core, "Разрешить одну запись", "allow");
                    await Has(core, "добавлен в эту папку", "written");
                    await Click(core, "Передать эту версию", "read", 90000);
                    await Has(core, "подтвердил сохранение", "receipt");
                }
                Record("passed");
                Result = 0;
            } catch (Exception ex) { Record(ex.GetType().Name); }
            finally { window.Close(); }
        }
    }
}
