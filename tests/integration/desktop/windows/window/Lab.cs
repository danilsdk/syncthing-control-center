// UI test entry point, compiled only with -Lab.
using System;
using System.Diagnostics;
using System.IO;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;

namespace SCC {
    internal static class Lab {
        static string root, mode;
        static bool started;
        static int connections;
        static string profile, generation, origin;
        internal static int Result = 1;

        internal static bool Configure(string[] args) {
            if (args.Length != 3) return false;
            root = Path.GetFullPath(args[1]);
            if (Path.GetDirectoryName(root) != Path.GetTempPath().TrimEnd('\\') ||
                !Regex.IsMatch(Path.GetFileName(root), @"\Ascc-window-[a-f0-9]{24}\z") ||
                (File.GetAttributes(root) & FileAttributes.ReparsePoint) != 0 ||
                !File.Exists(Path.Combine(root, "lab"))) return false;
            Program.Kit = Path.GetFullPath(args[0]);
            Program.Home = Path.Combine(root, "profile");
            Program.Background = false;
            mode = args[2];
            return true;
        }

        internal static void Record(string stage) {
            File.AppendAllText(Path.Combine(root, "result"), stage + " " +
                Program.SinceStart.ElapsedMilliseconds + "ms\n");
        }

        internal static async void Shown(MainWindow window) {
            Record("window");
            await Task.Delay(130000);
            if (!window.IsDisposed) {
                Record("timeout");
                window.Close();
            }
        }

        static async Task Until(CoreWebView2 core, string expression, string stage, int limit) {
            var clock = Stopwatch.StartNew();
            while (clock.ElapsedMilliseconds < limit) {
                string value = await core.ExecuteScriptAsync("(()=>{" + expression + "})()");
                if (value == "true") { Record(stage); return; }
                await Task.Delay(140);
            }
            Record("timeout-" + stage);
            throw new TimeoutException();
        }

        static async Task Reconnect(MainWindow window, CoreWebView2 core, Channel active) {
            int step = ++connections;
            try {
                await Until(core, "return location.pathname==='/' && !!document.querySelector('#root input[type=password]')",
                    "login-" + step, 42000);
                if (step == 1) {
                    profile = active.Profile;
                    generation = active.Generation;
                    origin = active.Origin;
                    core.ProcessFailed += (sender, e) => {
                        if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited)
                            Record("renderer-exit");
                    };
                    // Fail only the page in this disposable WebView. The call can fail
                    // as its renderer disappears. Require the actual ProcessFailed event.
                    try { await core.CallDevToolsProtocolMethodAsync("Page.crash", "{}"); }
                    catch (Exception) { }
                    return;
                }
                if (active.Profile != profile) throw new InvalidDataException();
                if (step == 2 && active.Generation == generation && active.Origin == origin) {
                    Record("renderer-restored");
                    var elapsed = Stopwatch.StartNew();
                    while (!File.Exists(Path.Combine(root, "restart"))) {
                        if (elapsed.ElapsedMilliseconds > 10000) throw new TimeoutException();
                        await Task.Delay(100);
                    }
                    // Stop as the owner in this window. A separate native connection
                    // would revoke the active window cookie before shutdown.
                    string password = File.ReadAllText(Path.Combine(root, "lab"));
                    if (!Regex.IsMatch(password, @"\A[a-f0-9]{48}\z")) throw new InvalidDataException();
                    await core.ExecuteScriptAsync(@"
                        (async () => {
                            const login = await fetch('/api/auth/login', {
                                method: 'POST', headers: {'Content-Type': 'application/json'},
                                body: JSON.stringify({login: 'demoowner', password: '" + password + @"'})
                            });
                            if (!login.ok) return;
                            const {csrf_token} = await login.json();
                            await fetch('/setup/stop', {method: 'POST', body: '{}',
                                headers: {'Content-Type': 'application/json',
                                    'X-SCC-Setup': 'desktop-v1', 'X-CSRF-Token': csrf_token}});
                        })();");
                    return;
                }
                if (step != 3 || active.Generation == generation || active.Origin == origin)
                    throw new InvalidDataException();
                Record("new-port");
                Result = 0;
            } catch (Exception ex) { Record(ex.GetType().Name); }
            window.Close();
        }

        static async Task Settings(CoreWebView2 core) {
            await Until(core, @"const button = Array.from(document.querySelectorAll('button'))
                .find(item => item.textContent.trim() === 'Настройки');
                if (!button || button.disabled) return false;
                button.click(); return true;", "settings", 10000);
            await Until(core, @"const select = document.querySelector('dialog.desktop-settings[open] select');
                if (!select || select.value !== 'system') return false;
                select.value = 'light';
                select.dispatchEvent(new Event('change', {bubbles:true}));
                return true;", "theme-selected", 5000);
            await Until(core, @"if (document.documentElement.dataset.desktopTheme !== 'light') return false;
                if (window.savedTheme === true) return true;
                if (!window.readingTheme) {
                    window.readingTheme = true;
                    fetch('/_desktop/preferences', {cache:'no-store'}).then(async response => {
                        window.savedTheme = response.ok && (await response.json()).theme === 'light';
                    }).finally(() => window.readingTheme = false);
                }
                return false;", "theme-saved", 10000);
            await Until(core, @"const dialog = document.querySelector('dialog.desktop-settings[open]');
                const button = Array.from(dialog.querySelectorAll('button'))
                    .find(item => item.textContent.trim() === 'Обслуживание и диагностика');
                if (!button) return false;
                button.click(); return true;", "maintenance", 5000);
            await Until(core, @"const panel = document.querySelector('details.maintenance[open]');
                return !!panel && panel.innerText.includes('Резервные копии');", "maintenance-open", 10000);
        }

        static async Task Observer(CoreWebView2 core) {
            string password = File.ReadAllText(Path.Combine(root, "reader"));
            if (!Regex.IsMatch(password, @"\A[a-f0-9]{48}\z")) throw new InvalidDataException();
            await Until(core, @"const form = document.querySelector('#root form');
                if (!form || !form.querySelector('input[name=password]')) return false;
                function fill(name, value) {
                    const input = form.elements.namedItem(name);
                    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, value);
                    input.dispatchEvent(new Event('input', {bubbles:true}));
                }
                fill('username', 'demoreader');
                fill('password', '" + password + @"');
                form.requestSubmit(); return true;", "reader-login", 20000);
            await Until(core, @"return document.body.innerText.includes('demoreader') &&
                !document.querySelector('dialog.desktop-settings, details.maintenance') &&
                !!document.querySelector('a[href^=""#/folders/""]');", "reader-panel", 20000);
            await core.ExecuteScriptAsync(@"
                (async () => {
                    const me = await (await fetch('/api/auth/me')).json();
                    const headers = {'X-SCC-Setup': 'desktop-v1', 'X-CSRF-Token': me.csrf_token};
                    const maintenance = await fetch('/setup/maintenance', {headers});
                    const stop = await fetch('/setup/stop', {method:'POST', headers});
                    window.denied = !!me.csrf_token && [maintenance, stop].every(
                        res => res.status === 403 && res.headers.get('X-SCC-Observer') === '1');
                })();");
            await Until(core, "return window.denied === true;", "observer-denied", 8000);
        }

        internal static async void Ready(MainWindow window, CoreWebView2 core, Channel active) {
            if (mode == "reconnect") {
                await Reconnect(window, core, active);
                return;
            }
            if (started) return;
            started = true;
            Record("connected");
            try {
                if (active.Allows("http://127.0.0.1:1/", false) ||
                    active.Allows("https://example.invalid/", true) ||
                    active.Allows(active.Origin + "/api/nodes", true) ||
                    !active.Allows(active.Origin + "/setup/",true))
                    throw new InvalidOperationException();
                string click = "var e=document.querySelector('[data-action=center]');if(e&&e.getClientRects().length&&!e.disabled){e.click();return true}return false;";
                if (mode == "observer") {
                    await Observer(core);
                } else if (mode == "device") {
                    await Until(core,click.Replace("=center","=device"),"device",18000);
                    await Until(core,"return document.body.innerText.includes('Подключение к центру')","invitation",20000);
                } else if (mode == "broken") {
                    await Until(core,click,"center",18000);
                    await Until(core,click.Replace("action=center","source=skip"),"skip",18000);
                    await Until(core,"return !!document.querySelector('#recovery:not([hidden])')","recovery",30000);
                } else if (mode == "resume") {
                    await Until(core,"return location.pathname==='/' && !!document.querySelector('#root input[type=password]')","login",42000);
                } else {
                    await Until(core,click,"center",18000);
                    await Until(core,click.Replace("action=center","source=managed"),"managed",18000);
                    string password = File.ReadAllText(Path.Combine(root, "lab"));
                    if (!Regex.IsMatch(password, @"\A[a-f0-9]{48}\z")) throw new InvalidDataException();
                    await Until(core,@"let b=document.querySelector('#owner button');if(!b||!b.getClientRects().length||b.disabled)return false;
document.querySelector('#login').value='demoowner';document.querySelector('#password').value='" + password + "';b.click();return true;","owner",75000);
                    await Until(core,"return !!(document.querySelector('#root .mast nav') && document.body.innerText.includes('demoowner') && location.pathname=='/');","panel",20000);
                    await Until(core,"let nav=document.querySelectorAll('#root .mast nav a');if(nav.length<2)return false;nav[1].click();return true;","devices",5000);
                    await Until(core,"return location.hash.includes('/devices') && document.querySelectorAll('#root .mast nav a')[1].getAttribute('aria-current')==='page';","devices-active",10000);
                    await Until(core,"return !document.cookie.includes('scc_window') && !location.href.includes('setup/#');","private",3000);
                    await Settings(core);
                    window.WindowState = FormWindowState.Minimized;
                    Record("minimized");
                    var elapsed = Stopwatch.StartNew();
                    while (!File.Exists(Path.Combine(root, "done")) && elapsed.ElapsedMilliseconds < 30000)
                        await Task.Delay(100);
                    if (window.WindowState == FormWindowState.Minimized) throw new InvalidOperationException();
                }
                Result = 0;
            } catch (Exception ex) { Record(ex.GetType().Name); }
            finally { window.Close(); }
        }
    }
}
