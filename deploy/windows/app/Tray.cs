using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;

namespace SCC {
    internal sealed partial class MainWindow {
        readonly NotifyIcon tray = new NotifyIcon();
        readonly ContextMenuStrip menu = new ContextMenuStrip();
        readonly ToolStripMenuItem stateLine = new ToolStripMenuItem("Проверяем состояние…");
        readonly ToolStripMenuItem auto = new ToolStripMenuItem("Запускать при входе в Windows");
        readonly ToolStripMenuItem quit = new ToolStripMenuItem("Завершить SCC…");
        readonly Stopwatch freshness = new Stopwatch();
        Snapshot current;
        bool stopping, dialogBusy, notifying, explained, exiting;
        string lastInvitation, lastFile, lastFolder;
        const string Consequences = "Расписания и наблюдение на этом компьютере остановятся. " +
            "SCC закроет свои службы. Отдельно запущенный Syncthing продолжит работу.\n\nЗавершить SCC?";
        const string Stale = "Не удалось подтвердить состояние. Проверьте запуск SCC.";
        const string Denied = "Проверьте подключение и войдите как владелец центра. Во время обслуживания действие недоступно.";

        void InitializeShell() {
            stateLine.Enabled = false;
            menu.Items.Add(stateLine);
            menu.Items.Add(new ToolStripSeparator());
            var open = new ToolStripMenuItem("Открыть SCC");
            open.Click += delegate { ShowWindow(); };
            menu.Items.Add(open);
            var settings = new ToolStripMenuItem("Настройки");
            settings.Click += async delegate { await OpenSettings(); };
            menu.Items.Add(settings);
            menu.Items.Add(auto);
#if !SCC_PREVIEW
            auto.Click += async delegate { await ChangeStartup(); };
#endif
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add(quit);
            quit.Click += async delegate { await RequestStop(); };
            menu.Opening += delegate {
                if (!Fresh()) SetStatus(null);
                bool allowed = Fresh() && current.CanChange && !stopping && !dialogBusy;
                quit.Enabled = allowed || ((channel == null || view == null) && !connecting && !stopping && !dialogBusy);
                quit.Text = channel == null || view == null ? "Закрыть окно запуска" : "Завершить SCC…";
                settings.Enabled = !stopping && !dialogBusy;
#if SCC_PREVIEW
                auto.Enabled = false;
                auto.Text = "В тестовой сборке автозапуск отключён";
#else
                auto.Enabled = allowed;
                try {
                    var registration = Startup.Inspect();
                    auto.Checked = registration == Registration.Installed;
                    auto.Text = registration == Registration.Conflict ? "Конфликт автозапуска…" :
                        registration == Registration.Legacy ? "Обновить автозапуск SCC…" : "Запускать при входе в Windows";
                } catch (Exception) { auto.Checked = false; auto.Enabled = false; auto.Text = "Автозапуск недоступен"; }
#endif
            };
            tray.Text = "SCC · Запуск";
            tray.ContextMenuStrip = menu;
            tray.Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            Icon = tray.Icon;
            tray.MouseClick += (s,e) => { if (e.Button == MouseButtons.Left) ShowWindow(); };
            tray.BalloonTipClicked += async delegate { await OpenInvitation(); };
            tray.Visible = true;
            FormClosing += (s, e) => {
#if !SCC_WINDOW_TEST
                if (exiting || e.CloseReason != CloseReason.UserClosing) return;
                e.Cancel = true;
                if (dialogBusy || stopping) return;
                Hide();
                ExplainBackground();
#else
                if (stopping && !exiting) e.Cancel = true;
#endif
            };
        }

        void DisposeShell() {
            tray.Visible = false;
            tray.Dispose();
            menu.Dispose();
        }

        bool Fresh() {
            return current != null && freshness.ElapsedMilliseconds < 7000;
        }

        void SetStatus(Snapshot snapshot) {
            current = snapshot;
            freshness.Restart();
            string text = snapshot == null ? "Нет свежего состояния" : snapshot.Caption;
            stateLine.Text = text;
            tray.Text = "SCC · " + text;
        }

        void ExplainBackground() {
            if (explained) return;
            explained = true;
            try {
                string root = Path.Combine(Program.Home, "window-v1");
                Startup.SafeDirectory(root);
                using (new FileStream(Path.Combine(root, "background-shown"), FileMode.CreateNew,
                                        FileAccess.Write, FileShare.None)) {}
            } catch (IOException) {
                if (File.Exists(Path.Combine(Program.Home, "window-v1", "background-shown"))) return;
            } catch (UnauthorizedAccessException) {}
            tray.ShowBalloonTip(4500, "SCC работает в фоне", "Нажмите значок SCC, чтобы вернуть окно. Для остановки выберите «Завершить SCC».", ToolTipIcon.Info);
        }

        void Notice(string text) {
            if (closing) return;
            ShowWindow();
#if SCC_SYSTEM_TEST
            Lab.Record("notice");
            Lab.Answer(this,1);
#endif
            MessageBox.Show(this, text, "Syncthing Control Center", MessageBoxButtons.OK, MessageBoxIcon.Information);
        }

        bool ConfirmStop() {
            ShowWindow();
            return MessageBox.Show(this, Consequences, "Завершение SCC", MessageBoxButtons.YesNo,
                MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) == DialogResult.Yes;
        }

        async Task OpenSettings() {
            ShowWindow();
            if (view == null || channel == null || !channel.Allows(view.CoreWebView2.Source, true)) return;
            try {
                string result = await view.CoreWebView2.ExecuteScriptAsync(@"(() => {
                    if (document.querySelector('dialog[open]')) return true;
                    const trigger = document.querySelector('button[aria-haspopup=dialog]:has(+dialog.desktop-settings)');
                    if (trigger) {trigger.click();return true;}
                    return location.pathname === '/setup/';
                })()");
                if (result != "true") Notice("Чтобы открыть настройки центра, войдите как владелец.");
            } catch (Exception) { Notice(Stale); }
        }

        // The native host independently authenticates the current WebView session.
        // Never pass a cookie or a CSRF value to a posted message.
        async Task<string> Permission(Channel active, Snapshot state) {
            if (view == null || active == null || active != channel || closing || !state.CanChange)
                throw new UnauthorizedAccessException();
            var browser = view;
            var core = browser.CoreWebView2;
            if (!active.Allows(core.Source, true)) throw new UnauthorizedAccessException();
            string session = null;
            if (state.ReadyOwner) {
                var cookies = await core.CookieManager.GetCookiesAsync(active.Origin + "/api/auth/me");
                foreach (var cookie in cookies) {
                    if (cookie.Name != "scc_session") continue;
                    if (session != null || !cookie.IsHttpOnly || cookie.Path != "/" || cookie.Domain != "127.0.0.1")
                        throw new UnauthorizedAccessException();
                    session = cookie.Value;
                }
            }
            await Task.Run(() => active.Authorize(state, session));
            if (active != channel || closing || view != browser || !active.Allows(core.Source, true))
                throw new UnauthorizedAccessException();
            return session;
        }

        async Task ChangeStartup() {
            if (dialogBusy || stopping || !Fresh()) return;
            dialogBusy = true;
            var active = channel;
            var state = current;
            try {
                var session = await Permission(active, state);
                Registration registration = Startup.Inspect();
                if (registration == Registration.Conflict) {
                    Notice("Другая запись использует имя SCC. Она сохранена без изменений.");
                    return;
                }
                if (session != await Permission(active, state)) throw new UnauthorizedAccessException();
                Startup.Change(registration);
                auto.Checked = Startup.Inspect() == Registration.Installed;
            } catch (UnauthorizedAccessException) { Notice(Denied); }
              catch (Exception) { Notice("Не удалось изменить автозапуск. Проверьте права доступа и вход владельца."); }
            finally { dialogBusy = false; }
        }

        async Task RequestStop() {
            if (dialogBusy || connecting || stopping) return;
            if (channel == null || view == null) { exiting = true; Close(); return; }
            if (!Fresh()) { Notice(Stale); return; }
            dialogBusy = true;
            var active = channel;
            var state = current;
            try {
                var session = await Permission(active, state);
                if (!ConfirmStop()) return;
                if (session != await Permission(active, state)) throw new UnauthorizedAccessException();
                stopping = true;
                monitor.Stop();
                await Task.Run(() => active.Stop(state, session));
                await WaitForStop();
            } catch (Exception) {
                stopping = false;
                if (!closing) { monitor.Start(); Notice(Denied); }
            } finally { dialogBusy = false; }
        }

        async Task WaitForStop() {
            stopping = true;
            monitor.Stop();
            tray.Text = "SCC · Проверяем остановку";
            var clock = Stopwatch.StartNew();
            while (!closing && clock.Elapsed.TotalSeconds < 45) {
                try {
                    if (!File.Exists(Path.Combine(Program.Home, "desktop.json")) && !Program.ProfileBusy()) {
                        exiting = true;
                        Close();
                        return;
                    }
                } catch (IOException) {}
                await Task.Delay(200);
            }
            if (closing) return;
            stopping = false;
            Notice("Остановка не подтверждена. SCC проверит связь со службами.");
            monitor.Start();
        }

        // LocalAlerts continues to own delivery events. Only local consent requests
        // originate here. A balloon is not a receipt for delivery or consent.
        async void CheckInvitation(Channel active, Snapshot state) {
            if (notifying || state.Stage != "paired" || state.Role != "device" || !state.CanChange || Visible) return;
            notifying = true;
            try {
                string id = await Task.Run(() => active.Invitation());
                if (closing || stopping || Visible || channel != active || id == null || !Fresh() ||
                    current.Stage != "paired" || current.Role != "device" || !current.CanChange ||
                    id == lastFile || id == lastFolder) return;
                if (id.StartsWith("file:", StringComparison.Ordinal)) lastFile = id;
                else lastFolder = id;
                lastInvitation = id;
#if SCC_SYSTEM_TEST
                Lab.Record("notification-request");
#endif
                tray.ShowBalloonTip(5000, "Syncthing Control Center", "В SCC ожидается решение. Откройте приложение для проверки.", ToolTipIcon.Info);
            } catch (Exception) { /* The pending request remains in the wizard. */ }
            finally { notifying = false; }
        }

        async Task<bool> OpenInvitation() {
            ShowWindow();
            var active = channel;
            string expected = lastInvitation;
            var browser = view;
            if (expected == null || active == null || browser == null || !Fresh() ||
                current.Stage != "paired" || current.Role != "device" || !current.CanChange) return false;
            try {
                string live = await Task.Run(() => active.Invitation());
                if (closing || stopping || !Visible || active != channel || live != expected || browser != view ||
                    !Fresh() || current.Stage != "paired" || !current.CanChange ||
                    !active.Allows(browser.CoreWebView2.Source, true)) return false;
                // A background WebView may still show the previous request. Match
                // the rendered id too. Never press a button or supply a decision.
                string script = @"(() => {
                    if (typeof shareState === 'undefined' || !shareState || document.querySelector('dialog[open]')) return false;
                    const expected = " + Json.Serialize(expected) + @";
                    const file = expected.startsWith('file:');
                    const match = file ? shareState.direct?.phase === 'requested' && 'file:' + shareState.direct.id === expected
                                       : shareState.phase === 'offered' && 'folder:' + shareState.operation === expected;
                    const section = document.querySelector(file ? '#peer-transfer' : '#sharing');
                    if (!match || !section?.getClientRects().length) return false;
                    section.scrollIntoView();
                    return true;
                })()";
                return await browser.CoreWebView2.ExecuteScriptAsync(script) == "true";
            } catch (Exception) { /* Opening the wizard grants no new authority. */ }
            return false;
        }
    }
}
