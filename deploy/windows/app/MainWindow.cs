using System;
using System.Drawing;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace SCC {
    internal sealed partial class MainWindow : Form {
        readonly CancellationTokenSource lifetime = new CancellationTokenSource();
        readonly System.Windows.Forms.Timer monitor = new System.Windows.Forms.Timer { Interval = 1800 };
        readonly Label status = new Label { Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleCenter };
        readonly Button retry = new Button { Text = "Повторить", Width = 152, Height = 40, Anchor = AnchorStyles.Top };
        readonly TableLayoutPanel splash = new TableLayoutPanel();
        readonly EventWaitHandle activation;
        RegisteredWaitHandle listener;
        WebView2 view;
        Channel channel;
        bool connecting, checking, resumeCenter, closing;
        int recoveries;

        internal MainWindow(EventWaitHandle activation) {
            this.activation = activation;
            Text = "Syncthing Control Center";
#if SCC_PREVIEW
            Text += " · Тестовый профиль на этом компьютере";
#endif
            Font = new Font("Segoe UI", 11);
            BackColor = Color.FromArgb(245, 248, 251);
            ForeColor = Color.FromArgb(24, 48, 70);
            AutoScaleMode = AutoScaleMode.Dpi;
            StartPosition = FormStartPosition.CenterScreen;
            Size area = Screen.PrimaryScreen.WorkingArea.Size;
            MinimumSize = new Size(540, 430);
            ClientSize = new Size(Math.Min(1270, area.Width - 48), Math.Min(830, area.Height - 86));
            splash.Dock = DockStyle.Fill;
            splash.ColumnCount = 1;
            splash.RowCount = 3;
            splash.RowStyles.Add(new RowStyle(SizeType.Percent, 50));
            splash.RowStyles.Add(new RowStyle(SizeType.Absolute, 90));
            splash.RowStyles.Add(new RowStyle(SizeType.Percent, 50));
            splash.Controls.Add(new Label {
                Text = "Syncthing Control Center", Dock = DockStyle.Fill, TextAlign = ContentAlignment.BottomCenter,
                Font = new Font("Segoe UI", 21, FontStyle.Bold)
            }, 0, 0);
            splash.Controls.Add(status, 0, 1);
            splash.Controls.Add(retry, 0, 2);
            Controls.Add(splash);
            retry.Click += delegate { recoveries = 0; Attach(true); };
            monitor.Tick += CheckCore;
            InitializeShell();
            Shown += OnShown;
            FormClosed += delegate {
                closing = true;
                DisposeShell();
                if (listener != null) listener.Unregister(null);
                lifetime.Cancel();
                monitor.Dispose();
                ReleaseView();
            };
            Message("Запускаем приложение…", false);
        }

        void OnShown(object sender, EventArgs args) {
            listener = ThreadPool.RegisterWaitForSingleObject(activation, delegate {
                try { BeginInvoke((Action)ShowWindow); } catch (InvalidOperationException) {}
            }, null, -1, false);
            if (Program.Background && tray.Visible) Hide();
#if SCC_LAB
            Lab.Shown(this);
#endif
            Attach(true);
        }

        internal void ShowWindow() {
            if (closing || stopping) return;
            Show();
            if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
            Activate();
            if (view != null) view.Focus();
#if SCC_LAB
            Lab.Record("activated");
#endif
        }

        void Message(string text, bool canRetry) {
            status.Text = text;
            splash.Visible = true;
            splash.BringToFront();
            retry.Visible = canRetry;
            if (canRetry) {
                ShowWindow();
                retry.Focus();
            }
        }

        void ReleaseView() {
            if (view == null) return;
            var old = view;
            view = null;
            Controls.Remove(old);
            old.Dispose();
        }

        async void Attach(bool launch) {
            if (connecting || closing) return;
            monitor.Stop();
            SetStatus(null);
            connecting = true;
            channel = null;
            ReleaseView();
            Message(launch ? "Подключаемся к службе SCC…" : "Восстанавливаем соединение…", false);
            try {
                var token = lifetime.Token;
                var active = await Task.Run(() => Program.Attach(launch, token));
                if (closing) return;
                channel = active;
                resumeCenter = active.Stage != "choose" && active.Stage != "owner" && active.Stage != "source";
                Message("Открываем панель…", false);
                await OpenView(active);
                if (!closing) monitor.Start();
            } catch (WebView2RuntimeNotFoundException) {
                Message("Компонент окна недоступен. Восстановите установку SCC.", true);
            } catch (Exception) {
                if (!closing) {
                    ReleaseView();
                    Message("Не удалось открыть SCC. Проверьте установку и повторите подключение.", true);
                }
            } finally { connecting = false; }
        }

        async Task OpenView(Channel active) {
            string root = Path.Combine(Program.Home, "window-v1");
            if (Directory.Exists(root) && (File.GetAttributes(root) & FileAttributes.ReparsePoint) != 0)
                throw new IOException();
            var browser = new WebView2 {
                Dock = DockStyle.Fill, AllowExternalDrop = false,
                CreationProperties = new CoreWebView2CreationProperties {
                    UserDataFolder = root, ProfileName = "scc-" + active.Generation,
                    IsInPrivateModeEnabled = true, Language = "ru-RU"
                }
            };
            view = browser;
            Controls.Add(browser);
            await browser.EnsureCoreWebView2Async();
            if (closing || view != browser) return;
            var core = browser.CoreWebView2;
            var options = core.Settings;
            options.AreDevToolsEnabled = options.AreDefaultContextMenusEnabled = false;
            options.AreHostObjectsAllowed = false;
            options.IsWebMessageEnabled = true;
            options.IsPasswordAutosaveEnabled = options.IsGeneralAutofillEnabled = false;
            options.AreBrowserAcceleratorKeysEnabled = options.IsBuiltInErrorPageEnabled = false;
            options.IsStatusBarEnabled = options.IsSwipeNavigationEnabled = false;
            core.NewWindowRequested += (s, e) => { e.Handled = true; };
            core.FrameNavigationStarting += (s, e) => { e.Cancel = true; };
            core.PermissionRequested += (s, e) => { e.State = CoreWebView2PermissionState.Deny; };
            await BindSystem(browser, active);
            if (closing || view != browser) return;
            core.LaunchingExternalUriScheme += (s, e) => { e.Cancel = true; };
            core.NavigationStarting += (s, e) => {
                if (view != browser || !active.Allows(e.Uri, true)) e.Cancel = true;
            };
            core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All,
                CoreWebView2WebResourceRequestSourceKinds.All);
            core.WebResourceRequested += (s, e) => {
                if (view != browser || !active.Allows(e.Request.Uri, false)) {
                    e.Response = core.Environment.CreateWebResourceResponse(null, 403, "Blocked", "");
                }
            };
            core.ProcessFailed += (s, e) => {
                if (view == browser && !closing) BeginInvoke((Action)(() => {
                    if (view != browser || closing || stopping) return;
                    if (++recoveries < 3) Attach(false);
                    else {
                        monitor.Stop();
                        ReleaseView();
                        Message("Компонент окна остановлен. Службы могут продолжать работу.", true);
                    }
                }));
            };
            core.NavigationCompleted += (s, e) => {
                if (view != browser || closing) return;
                if (e.IsSuccess && e.HttpStatusCode >= 200 && e.HttpStatusCode < 300) {
                    splash.Visible = false;
                    browser.BringToFront();
                    if (Visible) browser.Focus();
                } else if (e.WebErrorStatus != CoreWebView2WebErrorStatus.OperationCanceled) {
                    Message("Панель временно недоступна. Повторите подключение.", true);
                }
            };
            var cookie = core.CookieManager.CreateCookie("scc_window", active.Cookie, "127.0.0.1", "/");
            cookie.IsHttpOnly = true;
            cookie.SameSite = CoreWebView2CookieSameSiteKind.Strict;
            core.CookieManager.AddOrUpdateCookie(cookie);
            core.Navigate(active.Origin + (active.Stage == "ready" ? "/" : "/setup/"));
#if SCC_LAB
            Lab.Ready(this, core, active);
#endif
        }

        async void CheckCore(object sender, EventArgs args) {
            if (checking || connecting || closing || stopping || channel == null || view == null) return;
            checking = true;
            var active = channel;
            try {
                var snapshot = await Task.Run(() => {
                    var current = new Channel(Program.Home);
                    if (active.Generation != current.Generation || active.Profile != current.Profile ||
                            active.Origin != current.Origin) throw new InvalidDataException();
                    return active.ReadStatus();
                });
                if (active != channel || closing || stopping) return;
                SetStatus(snapshot);
                string stage = snapshot.Stage;
                CheckInvitation(active, snapshot);
                if (stage == "owner" || stage == "choose" || stage == "source") resumeCenter = false;
                if (resumeCenter && stage == "ready") {
                    resumeCenter = false;
                    if (active.Stage != "ready" && view.Source != null && view.Source.AbsolutePath == "/setup/")
                        view.CoreWebView2.Navigate(active.Origin + "/");
                }
            } catch (Exception) {
                if (active == channel && !closing && !stopping) Attach(false);
            } finally { checking = false; }
        }
    }
}
