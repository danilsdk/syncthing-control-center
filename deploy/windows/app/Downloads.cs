using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace SCC {
    internal sealed partial class MainWindow {
        internal static bool ExchangeName(string name) {
            return Publication.ValidName(name) && Regex.IsMatch(name, @"\.(jpg|jpeg|png|webp|heic|heif|txt|pdf)\z",
                RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);
        }

        // WebView never selects the final path. Even on Ctrl+S or a scripted
        // download the default disposition is cancellation.
        async void Download(WebView2 browser, Channel active, CoreWebView2DownloadStartingEventArgs args) {
            args.Handled = true;
            args.Cancel = true;
            int epoch = document;
            if (dialogBusy || !Current(browser, active, epoch) || !Visible) return;
            var transfer = args.DownloadOperation;
            string url = transfer.Uri, prefix = "blob:" + active.Origin + "/";
            Guid copy;
            if (!url.StartsWith(prefix, StringComparison.Ordinal) ||
                !Guid.TryParseExact(url.Substring(prefix.Length), "D", out copy)) return;
            string name = Path.GetFileName(args.ResultFilePath);
            bool move = name == "SCC.sccmove" && new Uri(browser.CoreWebView2.Source).AbsolutePath == "/setup/";
            if (!move && !ExchangeName(name)) return;
            var hold = args.GetDeferral();
            string scratch = null;
            dialogBusy = true;
            try {
                await Task.Yield();
                var core = browser.CoreWebView2;
                if (!Current(browser, active, epoch) || await core.ExecuteScriptAsync(
                    "window.sccTakeIntent?.('" + (move ? "move" : "exchange") + "')") != "true") return;
                var state = await Task.Run(() => active.ReadStatus());
                if (move ? state.Stage != "retired" : !state.ReadyOwner) return;
                string session = await Permission(active, state);
                if (!Current(browser, active, epoch)) return;
                long size;
                string path, digest;
                if (move) {
                    // The retired profile owns exactly one immutable sealed transfer.
                    hold.Complete(); hold = null;
                    path = Path.Combine(Program.Home, "outgoing.sccmove");
                    var archive = new FileInfo(path);
                    if ((archive.Attributes & FileAttributes.ReparsePoint) != 0 ||
                        archive.Length < 28 || archive.Length > 256L * 1024 * 1024) return;
                    size = archive.Length;
                    digest = await Task.Run(() => { using (var f = File.OpenRead(path)) return Publication.Hash(f); });
                } else {
                    var clock = Stopwatch.StartNew();
                    digest = null; size = 0;
                    while (clock.ElapsedMilliseconds < 4000) {
                        if (!Current(browser, active, epoch)) return;
                        var raw = await core.ExecuteScriptAsync("window.sccExchange(" + Json.Serialize(url) + ")");
                        var value = Json.Deserialize<Dictionary<string,object>>(raw);
                        if (value == null || value.Count != 2) return;
                        size = (int)value["size"];
                        digest = value["hash"] as string;
                        if (digest != null) break;
                        await Task.Delay(50);
                    }
                    if (size < 1 || size > 15728640 || digest == null ||
                        !Regex.IsMatch(digest, @"\A[0-9a-f]{64}\z")) return;
                    string root = Path.Combine(Program.Home, "window-v1");
                    Startup.SafeDirectory(root);
                    path = scratch = Path.Combine(root, Guid.NewGuid().ToString("N") + ".bin");
                    args.ResultFilePath = path;
                    args.Cancel = false;
                    hold.Complete(); hold = null;
                    while (transfer.State == CoreWebView2DownloadState.InProgress) {
                        if (!Current(browser, active, epoch) || clock.Elapsed.TotalSeconds > 60 || transfer.BytesReceived > size) {
                            transfer.Cancel();
                            throw new IOException();
                        }
                        await Task.Delay(80);
                    }
                    if (transfer.State != CoreWebView2DownloadState.Completed || transfer.BytesReceived != size ||
                        transfer.ResultFilePath != path) throw new IOException();
                }
                if (!Visible || !Current(browser,active,epoch) || session != await Permission(active,state)) return;
                var timer = Stopwatch.StartNew();
                using (var target = Publication.Choose(this, name, move ? "Сохранить перенос SCC" : "Сохранить копию файла")) {
                    if (target == null) return;
                    await Task.Run(() => { using (var f = File.OpenRead(path)) target.Stage(f, size, digest); });
                    if (session != await Permission(active, state) || !Current(browser,active,epoch) ||
                        timer.Elapsed.TotalSeconds > 180) throw new UnauthorizedAccessException();
                    target.Commit();
                }
            } catch (Exception) {
                if (Current(browser, active, epoch)) Notice("Не удалось сохранить файл. Проверьте права, место на диске и повторите выбор.");
            } finally {
                if (hold != null) hold.Complete();
                dialogBusy = false;
                if (scratch != null) {
                    try { File.Delete(scratch); } catch (IOException) {} catch (UnauthorizedAccessException) {}
                }
                if (browser == view && Visible) browser.Focus();
            }
        }
    }
}
