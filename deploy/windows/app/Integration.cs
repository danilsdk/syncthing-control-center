using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace SCC {
    internal sealed partial class MainWindow {
        int document;
        readonly HashSet<string> consumed = new HashSet<string>();
        static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 10000, RecursionLimit = 5 };

        // This closure captures a single real click in this document. It cannot
        // ask the host to run commands, read paths, or choose an origin.
        const string Bootstrap = @"(() => {
            if (top !== self || location.origin !== '__ORIGIN__') return;
            let intent, at, report, download;
            const now = performance.now.bind(performance);
            const copies = new Map(), create = URL.createObjectURL.bind(URL), revoke = URL.revokeObjectURL.bind(URL);
            URL.createObjectURL = blob => {
                const url = create(blob);
                if (blob instanceof Blob && blob.size && blob.size <= 15728640) {
                    const value = {size:blob.size, hash:null};
                    if(copies.size >= 24) copies.delete(copies.keys().next().value);
                    copies.set(url,value);
                    blob.arrayBuffer().then(raw=>crypto.subtle.digest('SHA-256',raw)).then(
                        sum => value.hash = Array.from(new Uint8Array(sum),x=>x.toString(16).padStart(2,'0')).join(''),
                        ()=>copies.delete(url));
                }
                return url;
            };
            URL.revokeObjectURL = url => {revoke(url);setTimeout(()=>copies.delete(url),15000);};
            Object.defineProperty(window,'sccExchange',{value:(url) => {
                if (!copies.has(url) || (download && (!download.isConnected || download.href !== url))) return null;
                return copies.get(url);
            }});
            const packages = Object.freeze(__PACKAGES__);
            const distribution = Object.freeze({v:1,platform:'windows-x64',signature:'unknown',packages});
            if(location.pathname === '/') Object.defineProperty(window, 'sccDistribution', {value:distribution});
            document.addEventListener('click', event => {
                if (!event.isTrusted) return;
                const button = event.target.closest('button,a');
                if (!button) return;
                at = now(); intent = report = download = null;
                if (button.matches('.diagnostic-preview[open] .actions button.primary')) {
                    report = button.closest('dialog').querySelector('pre');
                    intent = 'diagnostics';
                } else if (button.matches('.desktop-installer .installer-platforms button')) {
                    const name = button.firstChild.textContent.trim();
                    if(name === 'Windows x64') intent = 'windows-x64';
                    if(name === 'macOS Apple Silicon') intent = 'macos-arm64';
                } else if (button.matches('#download-center')) intent = 'move';
                else if (button.matches('.file-copy a[download]')) {
                    intent = 'exchange'; download = button;
                } else if(button.closest('.storage-fields') && button.textContent.trim()==='Скачать напрямую')
                    intent = 'direct';
                else if(button.matches('button[data-action=stop]')) {
                    if(!window.confirm('Расписания и наблюдение на этом компьютере остановятся. Отдельно запущенный Syncthing продолжит работу. Завершить SCC?')) {
                        event.preventDefault(); event.stopImmediatePropagation();
                    } else intent = 'stop';
                }
            }, true);
            Object.defineProperty(window,'sccTakeIntent',{value:(expected) => {
                if ((intent !== expected && !(expected === 'exchange' && intent === 'direct')) || now()-at > (intent==='direct' ? 120000 : 15000)) return false;
                intent = null;
                return true;
            }});
            Object.defineProperty(window,'sccPreview',{value:(id) => {
                if(!report || !report.isConnected || report.dataset.sccReport !== id ||
                    report !== document.querySelector('.diagnostic-preview[open] pre[data-scc-report]') ||
                    document.querySelectorAll('pre[data-scc-report]').length !== 1) return null;
                return report.textContent;
            }});
            if(location.pathname === '/setup/') {
                document.addEventListener('DOMContentLoaded',() => {
                    const label = document.getElementById('startup'), note = document.getElementById('startup-hint');
                    if(label && note) {
                        const wrapper = document.createElement('span');
                        wrapper.hidden=true;
                        label.replaceWith(wrapper);
                        wrapper.appendChild(label);
                        note.textContent='Автозапуск настраивается через значок SCC в области уведомлений Windows.';
                    }
                });
            }
        })()";

        async Task BindSystem(WebView2 browser, Channel active) {
            var core = browser.CoreWebView2;
#if SCC_SYSTEM_TEST
            Lab.InterceptPrompts(core);
#endif
            var packages = Installer.Availability();
            await core.AddScriptToExecuteOnDocumentCreatedAsync(Bootstrap
                .Replace("__ORIGIN__", active.Origin).Replace("__PACKAGES__", Json.Serialize(packages)));
            core.NavigationStarting += (s,e) => {
                if (view == browser && active.Allows(e.Uri, true)) document++;
            };
            core.WebMessageReceived += async (s,e) => {
                if (view != browser || channel != active || closing || e.Source != core.Source ||
                    !active.Allows(e.Source, true) || new Uri(e.Source).AbsolutePath != "/") return;
                var message = DesktopMessage.Read(e.WebMessageAsJson);
                if (message == null || consumed.Count >= 8192 || !consumed.Add(message.Id)) return;
                await HandleMessage(browser, active, document, message);
            };
            core.DownloadStarting += (s,e) => Download(browser, active, e);
#if !SCC_WINDOW_TEST
            core.WebResourceRequested += (s,e) => {
                if (e.Request.Method != "POST" || !active.Allows(e.Request.Uri, false)) return;
                string path = new Uri(e.Request.Uri).AbsolutePath;
                if (path == "/setup/enable" || path == "/setup/disable") {
                    e.Response = core.Environment.CreateWebResourceResponse(null, 403, "Use SCC", "");
                } else if (path == "/setup/stop") {
                    StopFromWizard(browser, active, document, e);
                }
            };
            core.WebResourceResponseReceived += async (s,e) => {
                if (active == channel && !closing && !stopping && e.Request.Method == "POST" &&
                    e.Request.Uri == active.Origin + "/setup/stop" && e.Response.StatusCode == 204) {
                    try { await WaitForStop(); } catch (Exception) { if (!closing) Notice(Stale); }
                }
            };
#endif
        }

        async void StopFromWizard(WebView2 browser, Channel active, int epoch, CoreWebView2WebResourceRequestedEventArgs e) {
            var hold = e.GetDeferral();
            var core = browser.CoreWebView2;
            var deny = core.Environment.CreateWebResourceResponse(null, 403, "Denied", "");
            bool allowed = false;
            try {
                await Task.Yield();
                if (!Current(browser, active, epoch) || dialogBusy || !Visible ||
                    core.Source != active.Origin + "/setup/" ||
                    await core.ExecuteScriptAsync("window.sccTakeIntent?.('stop')") != "true") return;
                var state = await Task.Run(() => active.ReadStatus());
                await Permission(active, state);
                allowed = !dialogBusy && Current(browser, active, epoch);
            } catch (Exception) { allowed = false; }
            finally {
                if (!allowed) e.Response = deny;
                hold.Complete();
            }
        }

        bool Current(WebView2 browser, Channel active, int epoch) {
            return !closing && !stopping && view == browser && channel == active &&
                epoch == document && active.Allows(browser.CoreWebView2.Source, true);
        }

        async Task<string> Preview(CoreWebView2 core, string id) {
            string value = await core.ExecuteScriptAsync("window.sccPreview(" + Json.Serialize(id) + ")");
            string text = Json.Deserialize<string>(value);
            DesktopMessage.ValidateReport(text);
            return text;
        }

        async Task HandleMessage(WebView2 browser, Channel active, int epoch, DesktopMessage message) {
            string outcome = "denied";
            bool acquired = false;
            var timer = System.Diagnostics.Stopwatch.StartNew();
            try {
                await Task.Yield(); // never open a nested message loop in a WebView2 callback
                if (!Current(browser, active, epoch) || dialogBusy || !Visible) return;
                dialogBusy = acquired = true;
                var core = browser.CoreWebView2;
                if (await core.ExecuteScriptAsync("window.sccTakeIntent?.(" + Json.Serialize(message.Target) + ")") != "true")
                    return;
                var state = await Task.Run(() => active.ReadStatus());
                if (!state.ReadyOwner) return;
                var session = await Permission(active, state);
                if (!Current(browser, active, epoch) || !Visible) return;
                Func<Task<bool>> allowed = async () => session == await Permission(active, state) &&
                    timer.Elapsed.TotalSeconds < 175 && Current(browser, active, epoch) && Visible;
                if (message.Action == "package") {
                    outcome = await Installer.Obtain(this, message.Target, allowed, lifetime.Token);
                    return;
                }
                string text = await Preview(core, message.Id);
                if (!await allowed()) return;
                using (var item = Publication.Choose(this,"scc-diagnostics.txt","Сохранить отчёт SCC")) {
                    if (item == null) { outcome = "cancelled"; return; }
                    if (!await allowed() || await Preview(core, message.Id) != text) return;
                    using (var stream = new MemoryStream(new UTF8Encoding(false, true).GetBytes(text))) {
                        item.Stage(stream, stream.Length, Publication.Hash(stream));
                    }
                    if (text != await Preview(core, message.Id) || !await allowed()) return;
                    item.Commit();
                    outcome = "saved";
                }
            } catch (Exception) { outcome = "denied"; }
            finally {
                if (acquired) dialogBusy = false;
                if (Current(browser, active, epoch)) {
                    try {
                        browser.CoreWebView2.PostWebMessageAsJson(Json.Serialize(new {
                            v=1, action="result", id=message.Id, status=outcome
                        }));
                        if (acquired) browser.Focus();
                    } catch (InvalidOperationException) {}
                }
            }
        }
    }
}
