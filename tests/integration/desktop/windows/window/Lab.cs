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

        internal static async void Ready(MainWindow window, CoreWebView2 core, Channel active) {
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
                if (mode == "device") {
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
