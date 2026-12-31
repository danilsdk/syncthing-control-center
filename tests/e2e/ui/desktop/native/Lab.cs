// Separate -Lab executable. Only the disposable SCC WebView receives key events.
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace SCC {
    internal static class Lab {
        static string root;
        static bool started;
        internal static int Result = 1;

        internal static bool Configure(string[] args) {
            if (args.Length != 2) return false;
            root = Path.GetFullPath(args[1]);
            Program.Home = Path.Combine(root, "profile");
            Program.Kit = Path.GetFullPath(args[0]);
            Program.Background = false;
            return Path.GetDirectoryName(root) == Path.GetTempPath().TrimEnd('\\') &&
                Regex.IsMatch(Path.GetFileName(root), @"\Ascc-input-[a-f0-9]{24}\z") &&
                (File.GetAttributes(root) & FileAttributes.ReparsePoint) == 0 &&
                (File.GetAttributes(Program.Home) & FileAttributes.ReparsePoint) == 0 &&
                File.Exists(Path.Combine(Program.Home, "desktop.json")) &&
                File.Exists(Path.Combine(root, "lab"));
        }

        internal static void Record(string step) {
            File.AppendAllText(Path.Combine(root, "steps"), step + "\n");
        }

        internal static async void Shown(MainWindow window) {
            await Task.Delay(85000);
            if (!window.IsDisposed) { Record("timeout"); window.Close(); }
        }

        static async Task Until(CoreWebView2 core, string script, string name) {
            var elapsed = Stopwatch.StartNew();
            while (elapsed.ElapsedMilliseconds < 10000) {
                if (await core.ExecuteScriptAsync("(()=>{" + script + "})()") == "true") {
                    Record(name);
                    return;
                }
                await Task.Delay(100);
            }
            Record("timeout-" + name);
            throw new TimeoutException();
        }

        static async Task Key(CoreWebView2 core, bool enter, bool shift) {
            string key = enter ? "Enter" : "Tab";
            foreach (string type in new [] {enter ? "keyDown" : "rawKeyDown", "keyUp"}) {
                string input = "{\"type\":\"" + type + "\",\"code\":\"" + key + "\",\"key\":\"" + key +
                    "\",\"windowsVirtualKeyCode\":" + (enter ? "13" : "9") + ",\"modifiers\":" + (shift ? "8" : "0") + "}";
                if (enter && type == "keyDown") input = input.TrimEnd('}') + ",\"text\":\"\\r\"}";
                await core.CallDevToolsProtocolMethodAsync("Input.dispatchKeyEvent", input);
            }
        }

        static async Task Display(MainWindow window, WebView2 browser, CoreWebView2 core, int width, int zoom, string name) {
            window.ClientSize = new Size(width, 630);
            browser.ZoomFactor = zoom;
            await Until(core, @"const el = document.documentElement;
                const buttons = [...document.querySelectorAll('#choices button')];
                return Math.abs(innerWidth - " + width + " / " + zoom + @" / (devicePixelRatio / " + zoom + @")) < 8 &&
                   el.scrollWidth <= el.clientWidth + 1 && buttons.length === 2 &&
                   buttons.every(b => b.clientWidth > 0 && b.scrollWidth <= b.clientWidth + 1 &&
                      b.getBoundingClientRect().right <= innerWidth + 1);", name);
            if (Math.Abs(browser.ZoomFactor - zoom) > 0.01) throw new InvalidDataException();
        }

        internal static async void Ready(MainWindow window, CoreWebView2 core, Channel active) {
            if (started) { Record("unexpected-reconnect"); window.Close(); return; }
            started = true;
            try {
                var browser = window.Controls.OfType<WebView2>().Single();
                if (browser.CoreWebView2 != core || active.Stage != "choose") throw new InvalidDataException();
                await Until(core, @"return location.pathname === '/setup/' &&
                    !!document.querySelector('#choices:not([hidden]) button[data-action=device]');", "choose");
                await Display(window, browser, core, 600, 1, "narrow");
                await Display(window, browser, core, 1020, 2, "zoom");
                await Display(window, browser, core, 930, 1, "restore");
                bool denied = false;
                core.PermissionRequested += (sender, e) => {
                    denied = e.PermissionKind == CoreWebView2PermissionKind.Notifications &&
                        e.State == CoreWebView2PermissionState.Deny;
                    // Keep the experiment closed even if the host handler regresses.
                    e.State = CoreWebView2PermissionState.Deny;
                    e.SavesInProfile = false;
                };
                browser.Focus();
                await Until(core, @"const first = document.querySelector('#choices [data-action=center]');
                    first.focus(); return document.activeElement === first;", "initial-focus");
                await core.ExecuteScriptAsync(@"window.probeKeys = [];
                    document.addEventListener('keydown', e => {
                        if (e.isTrusted) window.probeKeys.push((e.shiftKey ? 'Shift+' : '') + e.key);
                    }, true);");
                await Key(core, false, false);
                await Until(core, @"return document.activeElement.dataset.action === 'device' &&
                    window.probeKeys.join() === 'Tab';", "tab");
                await Key(core, false, true);
                await Until(core, @"return document.activeElement.dataset.action === 'center' &&
                    window.probeKeys.join() === 'Tab,Shift+Tab';", "reverse");
                await Key(core, false, false);
                await Until(core, "return document.activeElement.dataset.action === 'device';", "refocus");
                await core.ExecuteScriptAsync(@"Notification.requestPermission().then(
                    answer => window.probePermission = answer); true");
                await Until(core, "return window.probePermission === 'denied';", "denied");
                if (!denied) throw new InvalidDataException();
                Record("host-denied");
                await Key(core, true, false);
                await Until(core, @"return window.probeKeys.join() === 'Tab,Shift+Tab,Tab,Enter' &&
                    document.body.innerText.includes('Подключение к центру');", "enter");
                Result = 0;
            } catch (Exception) { Record("failed"); }
            window.Close();
        }
    }
}
