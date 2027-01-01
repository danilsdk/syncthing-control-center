// Compiled only by -SystemLab. No arbitrary profile, UI command or path from a page.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;

namespace SCC {
    internal static class Lab {
        internal static string Root, Mode, NextName;
        internal static int Result = 1;
        static bool started;
        internal static bool Configure(string[] args) {
            if (args.Length != 3 || (args[2] != "center" && args[2] != "device" && args[2] != "paired" &&
                args[2] != "file" && args[2] != "move" && args[2] != "receive")) return false;
            Root = Path.GetFullPath(args[1]);
            Mode = args[2];
            if (Path.GetDirectoryName(Root) != Path.GetTempPath().TrimEnd('\\') ||
                !Regex.IsMatch(Path.GetFileName(Root), @"\Ascc-system-[a-f0-9]{24}\z") ||
                (File.GetAttributes(Root) & FileAttributes.ReparsePoint) != 0 ||
                !File.Exists(Path.Combine(Root, "lab"))) return false;
            Program.Kit = Path.GetFullPath(args[0]);
            Program.Home = Path.Combine(Root, Mode == "receive" ? "receiver" : "profile");
            Program.Background = Mode == "paired" || Mode == "file";
            return true;
        }

        internal static void Record(string text) {
            File.AppendAllText(Path.Combine(Root,"result"),text+" "+Program.SinceStart.ElapsedMilliseconds+"ms\n");
        }

        internal static void Shown(MainWindow window) { Record("window"); }
        internal static void SystemClose(IntPtr window) {
            // WM_SYSCOMMAND / SC_CLOSE, delivered to this window only.
            SendMessage(window,0x112,(IntPtr)0xF060,null);
        }
        internal static int Prompts;
        internal static void InterceptPrompts(CoreWebView2 core) {
            core.Settings.AreDefaultScriptDialogsEnabled=false;
            core.ScriptDialogOpening+=(s,e)=>{
                if (e.Kind==CoreWebView2ScriptDialogKind.Confirm && e.Message.EndsWith("Завершить SCC?")) {
                    Record("wizard-confirm");
                    if (++Prompts==2) e.Accept();
                }
            };
        }

        internal static async void Ready(MainWindow window, CoreWebView2 core, Channel active) {
            if (started) return;
            started = true;
            try {
                if (Mode != "receive") Contracts();
                await window.SystemRun(core, active);
            } catch (Exception ex) {
                Record("failed-" + ex.GetType().Name + "-" + ex.HResult);
                foreach(var frame in new StackTrace(ex).GetFrames()) {
                    if (frame.GetMethod().DeclaringType.Namespace == "SCC")
                        Record(frame.GetMethod().Name);
                }

                window.EndTest();
            }
        }

        [DllImport("user32.dll")] static extern IntPtr GetLastActivePopup(IntPtr hwnd);
        [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
        [DllImport("user32.dll")] static extern IntPtr GetDlgItem(IntPtr hwnd, int id);
        [DllImport("user32.dll")] static extern bool PostMessage(IntPtr hwnd, uint message, IntPtr w, IntPtr l);
        [DllImport("user32.dll",CharSet=CharSet.Unicode)]
        static extern int GetClassName(IntPtr hwnd, StringBuilder name, int capacity);

        [DllImport("user32.dll",CharSet=CharSet.Unicode)]
        static extern IntPtr SendMessage(IntPtr hwnd, uint message, IntPtr w, string text);

        internal static void Answer(Form owner, int button) {
            var timer = new Timer { Interval=500 };
            int tries = 0;
            timer.Tick += (s,e) => {
                if (++tries > 70 || owner.IsDisposed) { timer.Stop(); timer.Dispose(); return; }
                var popup = GetLastActivePopup(owner.Handle);
                uint pid;
                var type = new StringBuilder(64);
                if (popup == owner.Handle || GetWindowThreadProcessId(popup,out pid) == 0 ||
                    pid != Process.GetCurrentProcess().Id || GetClassName(popup,type,64) == 0 ||
                    type.ToString() != "#32770") return;
                var control = GetDlgItem(popup,button);
                if (control == IntPtr.Zero) return;
                timer.Stop();
                timer.Dispose();
                if (button == 1 && chosen != null) {
                    // Explorer may ignore InitialDirectory and strip the directory
                    // from FileName. Set the full path in the open common dialog.
                    SendMessage(popup,0x468,(IntPtr)0x480,chosen);
                }
                Record("dialog-"+button);
                PostMessage(popup,0x111,(IntPtr)button,control);
            };
            timer.Start();
        }

        delegate bool Enumerate(IntPtr hwnd, IntPtr data);
        [DllImport("user32.dll")] static extern bool EnumWindows(Enumerate check, IntPtr data);
        [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr parent, Enumerate check, IntPtr data);
        [DllImport("user32.dll")] static extern int GetDlgCtrlID(IntPtr hwnd);
        [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr hwnd, uint flag);
        [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
        [DllImport("user32.dll",CharSet=CharSet.Unicode)]
        static extern IntPtr SendMessageTimeout(IntPtr hwnd, uint message, IntPtr w,
            string text, uint flags, uint timeout, out IntPtr sent);

        static bool ClassIs(IntPtr hwnd, string expected) {
            var name = new StringBuilder(70);
            return GetClassName(hwnd, name, name.Capacity)>0 && name.ToString()==expected;
        }

        // Address only a new dialog belonging to the current WebView2 test host.
        // Never use the active window, clipboard, keyboard or a remembered filename.
        internal static async Task SelectInput(IntPtr owner, uint browser, string name) {
            var deadline = Stopwatch.StartNew();
            uint self = (uint)Process.GetCurrentProcess().Id;
            if (browser == 0) throw new InvalidDataException();
            string engine;
            using (var process = Process.GetProcessById((int)browser))
                engine = process.MainModule.FileName;
            while(deadline.ElapsedMilliseconds < 15000) {
                await Task.Delay(150);
                IntPtr dialog=IntPtr.Zero;
                EnumWindows((hwnd,unused)=>{
                    uint pid;
                    if (GetWindowThreadProcessId(hwnd,out pid)==0 || GetAncestor(hwnd,3)!=owner ||
                        !IsWindowVisible(hwnd) || !ClassIs(hwnd,"#32770") ||
                        GetDlgItem(hwnd,1)==IntPtr.Zero || GetDlgItem(hwnd,2)==IntPtr.Zero) return true;
                    // WebView2 can give the picker to a separate utility process.
                    if (pid!=self && pid!=browser) {
                        try {
                            using (var process=Process.GetProcessById((int)pid))
                                if (process.MainModule.FileName!=engine) return true;
                        } catch(Exception) { return true; }
                    }
                    dialog=hwnd;return false;
                },IntPtr.Zero);
                if (dialog==IntPtr.Zero) continue;
                int button=2;
                try {
                    if (name!=null) {
                        var fields=new List<IntPtr>();
                        EnumChildWindows(dialog,(hwnd,unused)=>{
                            int id=GetDlgCtrlID(hwnd);
                            if (ClassIs(hwnd,"Edit") && (id==0x47c || id==0x480) && IsWindowVisible(hwnd))
                                fields.Add(hwnd);
                            return true;
                        },IntPtr.Zero);
                        if (fields.Count==0 && deadline.ElapsedMilliseconds<8000) {
                            dialog=IntPtr.Zero;
                            continue;
                        }
                        Assert(fields.Count==1 && Publication.ValidName(name));
                        string path=Path.GetFullPath(Path.Combine(Root,name));
                        Assert(Path.GetDirectoryName(path)==Root && File.Exists(path) &&
                               (File.GetAttributes(path)&FileAttributes.ReparsePoint)==0);
                        IntPtr sent;
                        Assert(SendMessageTimeout(fields[0],0x000c,IntPtr.Zero,path,2,3000,out sent)!=IntPtr.Zero
                            && sent!=IntPtr.Zero);
                        button=1;
                    }
                } finally {
                    if (dialog!=IntPtr.Zero) {
                        var control=GetDlgItem(dialog,button);
                        Assert(control!=IntPtr.Zero && PostMessage(dialog,0x111,(IntPtr)button,control));
                    }
                }
                Record(button==1 ? "open-selected" : "open-cancelled");
                return;
            }
            throw new TimeoutException();
        }

        static string chosen;
        internal static void VerifyChoice(string path) {
            if (Path.GetDirectoryName(path) != Root) {
                Record("invalid-dialog-directory");
                throw new InvalidDataException();
            }
            Record("destination-checked");
            if (path != chosen) throw new InvalidDataException();
            chosen = null;
        }

        internal static void Choose(Form owner, SaveFileDialog dialog) {
            if (!Publication.ValidName(NextName)) throw new InvalidDataException();
            dialog.AutoUpgradeEnabled = false;
            dialog.InitialDirectory = Root;
            dialog.FileName = chosen = Path.Combine(Root, NextName);
            Answer(owner, NextName == "Отмена.txt" ? 2 : 1);
            NextName = null;
        }

        internal static void Assert(bool ok) {
            if (!ok) throw new InvalidOperationException();
        }

        static void Contracts() {
            string body = "{\"v\":1,\"id\":\"0123456789abcdef0123456789abcdef\",\"action\":\"save\",\"purpose\":\"diagnostics\"}";
            Assert(DesktopMessage.Read(body) != null);
            foreach (string invalid in new [] {body.Replace("\"v\":1","\"v\":1,\"v\":1"),
                    body.Replace(":1,",":\"1\","),body.Replace(":1,",":2,"),body.Replace("save","shell"),
                    body.Replace("{","{\"path\":\"file\","),body.Replace("0123","X123"),body+"{}"})
                Assert(DesktopMessage.Read(invalid)==null);
            Assert(Installer.Asset(new Uri("https://release-assets.githubusercontent.com/github-production-release-asset/42/ab-12?a=b")));
            foreach (var address in new [] {"http://release-assets.githubusercontent.com/github-production-release-asset/42/ab-12",
                "https://release-assets.githubusercontent.com.invalid/github-production-release-asset/42/ab-12",
                "https://release-assets.githubusercontent.com:4901/github-production-release-asset/42/ab-12",
                "https://127.0.0.1/","https://github.com/"}) Assert(!Installer.Asset(new Uri(address)));
            using (var stream = File.OpenRead(Application.ExecutablePath)) Assert(Installer.X64(stream));
            Assert(!new Snapshot("ready","center","updating").CanChange);
            Assert(!new Snapshot("paired","device","unknown").CanChange);
            Assert(!MainWindow.ExchangeName("report.exe") && !MainWindow.ExchangeName("..\\a.txt") &&
                   !MainWindow.ExchangeName("NUL.txt") && MainWindow.ExchangeName("Выбор 例.txt"));
            var release = new Installer.Release("SCC/1\nstable\nwindows-x64\nv1.0.0\n4096\n" + new string('a',64) + "\n");
            Assert(release.Source.AbsoluteUri == "https://github.com/danilsdk/syncthing-control-center/releases/download/v1.0.0/SCC-Windows-x64.exe");
            try { Installer.Publisher(Application.ExecutablePath); throw new InvalidOperationException(); }
            catch (System.Security.Cryptography.CryptographicException) {}
            Record("schema-and-restrictions");

            Startup.SafeDirectory(Startup.Folder);
            File.WriteAllText(Startup.Legacy,"other");
            Assert(Startup.Inspect()==Registration.Conflict);
            try { Startup.Change(Registration.None); throw new InvalidOperationException(); } catch(IOException) {}
            Assert(File.ReadAllText(Startup.Legacy)=="other");
            foreach(bool desktop in new [] {false,true}) {
                File.WriteAllText(Startup.Legacy,Startup.Previous(desktop), new UTF8Encoding(false));
                Assert(Startup.Inspect()==Registration.Legacy);
                Startup.Change(Registration.Legacy);
                Assert(Startup.Inspect()==Registration.Installed && !File.Exists(Startup.Legacy));
                Startup.Change(Registration.Installed);
                Assert(Startup.Inspect()==Registration.None);
            }
            Record("shortcut-migration-and-foreign-preserved");

            string path=Path.Combine(Root,"protected.txt");
            File.WriteAllText(path,"before");
            using(var target=new Publication(path,".txt"))
            using(var input=new MemoryStream(new byte[]{1,2,3})) {
                target.Stage(input,3,Publication.Hash(input));
                File.WriteAllText(path,"concurrently changed");
                try {target.Commit();throw new InvalidOperationException();} catch(IOException) {}
            }
            Assert(File.ReadAllText(path)=="concurrently changed");
            using(var target=new Publication(path,".txt"))
            using(var input=new MemoryStream(new byte[]{1,2,3})) {
                try { target.Stage(input,3,"wrong"); throw new InvalidOperationException(); }
                catch(InvalidDataException) {}
            }
            Assert(File.ReadAllText(path)=="concurrently changed");
            Assert(Directory.GetFiles(Root,"*.part").Length==0);
            using(var target=new Publication(path,".txt"))
            using(var input=new MemoryStream(new byte[]{1,2,3})) {
                target.Stage(input,3,Publication.Hash(input));
                var files=Directory.GetFiles(Root,"*.part");
                Assert(files.Length==1);
                File.WriteAllBytes(files[0],new byte[]{9,9,9});
                try { target.Commit(); throw new InvalidOperationException(); } catch(InvalidDataException) {}
            }
            Assert(File.ReadAllText(path)=="concurrently changed");
            Assert(Directory.GetFiles(Root,"*.part").Length==0);
            using(var target=new Publication(path,".txt"))
            using(var input=new MemoryStream(new byte[]{1,2,3})) {
                target.Stage(input,3,Publication.Hash(input));
                target.Commit();
            }
            Assert(File.ReadAllBytes(path).Length==3);
            Record("stale-target-bad-digest-replacement");
        }
    }

    internal sealed partial class MainWindow {
        internal void EndTest() { exiting=true; Close(); }

        static async Task Until(CoreWebView2 core, string check, string stage) {
            var timer=Stopwatch.StartNew();
            while(timer.ElapsedMilliseconds<18000) {
                if (await core.ExecuteScriptAsync("(()=>{"+check+"})()")=="true") {
                    Lab.Record(stage);
                    return;
                }
                await Task.Delay(130);
            }
            Lab.Record("timeout-"+stage);
            throw new TimeoutException();
        }

        static async Task Press(CoreWebView2 core, string selector) {
            var json = new JavaScriptSerializer();
            string rect=await core.ExecuteScriptAsync(@"(()=>{const e=document.querySelector("+json.Serialize(selector)+@");
                e.scrollIntoView({block:'center'});const r=e.getBoundingClientRect();
                return [Math.floor(r.x+r.width/2),Math.floor(r.y+r.height/2)]})()");
            var point=json.Deserialize<int[]>(rect);
            foreach(string kind in new [] {"mousePressed","mouseReleased"})
                await core.CallDevToolsProtocolMethodAsync("Input.dispatchMouseEvent",json.Serialize(new {
                    type=kind, x=point[0], y=point[1], button="left", clickCount=1
                }));
        }

        async Task ProbeReport(CoreWebView2 core, Channel active) {
            string pass=File.ReadAllText(Path.Combine(Lab.Root,"lab"));
            if(!Regex.IsMatch(pass,@"\A[a-f0-9]{48}\z")) throw new InvalidDataException();
            await Until(core,@"const f=document.querySelector('#root form');
                if(!f || !f.elements.namedItem('password'))return false;
                for(let [key,value] of [['username','demoowner'],['password','"+ pass +@"']]) {
                  let field=f.elements.namedItem(key);
                  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(field,value);
                  field.dispatchEvent(new Event('input',{bubbles:true}));
                } f.requestSubmit();return true;","login");
            await Until(core,"return window.sccDistribution?.platform==='windows-x64' && !!document.querySelector('.desktop-settings')","panel");
            var snapshot=await Task.Run(()=>active.ReadStatus());
            await Permission(active,snapshot);
            Lab.Record("owner");
            var former = await Permission(active,snapshot);
            await core.ExecuteScriptAsync(@"(async()=>{
                const me=await (await fetch('/api/auth/me')).json();
                let result=await fetch('/api/auth/logout',{method:'POST',headers:{'X-CSRF-Token':me.csrf_token}});
                window.sccSignedOut=result.status===204;
            })()");
            await Until(core,"return window.sccSignedOut===true","logged-out");
            bool blocked=false;
            try { await Permission(active,snapshot); } catch (Exception) { blocked=true; }
            Lab.Assert(blocked && Program.ProfileBusy());
            await core.ExecuteScriptAsync(@"(async()=>{
                const result=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},
                    body:JSON.stringify({login:'demoowner',password:'"+pass+@"'})});
                if(result.ok)location.reload();
            })()");
            await Until(core,"return !window.sccSignedOut && !!document.querySelector('.desktop-settings')","signed-in-again");
            Lab.Assert(former!=await Permission(active,snapshot));
            Lab.Record("account-rechecked");
            await Until(core,@"const a=document.querySelector('a[href=""#/devices""]');
                if(!a)return false;a.click();return true;","devices");
            await Until(core,"return !!document.querySelector('.desktop-installer .installer-platforms button')","package-panel");
            await Press(core,".desktop-installer .installer-platforms button");
            await Until(core,"return document.querySelector('.installer-result')?.textContent.includes('пока')","missing-installer");
            Lab.Assert(!File.Exists(Path.Combine(Lab.Root,"SCC-Windows-x64.exe")));
            await Until(core,@"const a=document.querySelector('a[href=""#/overview""]');
                if(!a)return false;a.click();return true;","return-overview");
            await OpenSettings();
            await Until(core,@"const d=document.querySelector('dialog.desktop-settings[open]');
                if(!d)return false;Array.from(d.querySelectorAll('button')).find(b=>b.textContent.includes('Обслуживание')).click();return true;",
                "tray-settings");
            await Until(core,@"const b=document.querySelector('details.maintenance[open] .diagnostics button');
                if(!b||b.disabled)return false;b.click();return true;","diagnostics");
            await Until(core,"return !!document.querySelector('dialog.diagnostic-preview[open] pre')","preview");
            string expected=Json.Deserialize<string>(await core.ExecuteScriptAsync("document.querySelector('.diagnostic-preview pre').textContent"));
            DesktopMessage.ValidateReport(expected);
            Lab.NextName="Отмена.txt";
            await Press(core,".diagnostic-preview button.primary");
            await Until(core,"return document.querySelector('.diagnostic-preview [role=status]')?.innerText.includes('отмен')","cancelled");
            Lab.Assert(!File.Exists(Path.Combine(Lab.Root,"Отмена.txt")));
            Lab.NextName="Отчёт 例.txt";
            await Press(core,".diagnostic-preview button.primary");
            await Until(core,"return document.querySelector('.diagnostic-preview [role=status]')?.innerText.trim()==='Отчёт сохранён.'","saved");
            Lab.Assert(File.ReadAllText(Path.Combine(Lab.Root,"Отчёт 例.txt"))==expected);
            Lab.Record("exact-preview-on-disk");
            await core.ExecuteScriptAsync("document.querySelector('dialog.diagnostic-preview button').click()");
        }

        // Inject a disposable file input and anchor in this lab build only.
        // Both selection and saving use actual Windows dialogs. CDP only clicks the control.
        async Task ProbeExchange(CoreWebView2 core) {
            await core.ExecuteScriptAsync(@"(()=>{const shell=document.createElement('section');shell.className='file-copy';
                shell.style='position:fixed;inset:30px;background:white;z-index:10000';
                shell.innerHTML='<input id=fixture type=file><a id=copy download=""Выбор 例.txt"">Сохранить</a>';
                document.body.appendChild(shell); return true})()");
            await core.ExecuteScriptAsync("document.querySelector('#fixture').oncancel=()=>window.sccCancelled=true");
            await core.ExecuteScriptAsync("document.querySelector('#fixture').onclick=e=>window.sccInputClick=e.isTrusted");
            var cancel=Lab.SelectInput(Handle,core.BrowserProcessId,null);
            await Press(core,"#fixture");
            Lab.Assert(await core.ExecuteScriptAsync("window.sccInputClick")=="true");
            await cancel;
            await Until(core,"return window.sccCancelled===true && !document.querySelector('#fixture').files.length","input-cancelled");
            var select=Lab.SelectInput(Handle,core.BrowserProcessId,"Выбор 例.txt");
            await Press(core,"#fixture");
            await select;
            await Until(core,@"let file=document.querySelector('#fixture').files[0];
                if(!file || file.name!=='Выбор 例.txt')return false;
                document.querySelector('#copy').href=URL.createObjectURL(file);return true;","input-fixture");
            Lab.NextName="Обмен 例.txt";
            await Press(core,"#copy");
            var timer=Stopwatch.StartNew();
            while(!File.Exists(Path.Combine(Lab.Root,"Обмен 例.txt")) && timer.ElapsedMilliseconds<18000)
                await Task.Delay(150);
            Lab.Assert(File.ReadAllText(Path.Combine(Lab.Root,"Обмен 例.txt"))=="demo for WebView2");
            Lab.Record("exchange-file");
        }

        async Task ProbeUpdate(CoreWebView2 core, Channel active) {
            core.Navigate(active.Origin+"/setup/");
            await Until(core,"return document.querySelector('#maintenance > summary')?.getClientRects().length>0","maintenance");
            await Press(core,"#maintenance > summary");
            await Until(core,"return document.querySelector('#update-file')?.getClientRects().length>0","owner-maintenance");
            string build=await core.ExecuteScriptAsync("document.querySelector('#build-info').textContent");
            var select=Lab.SelectInput(Handle,core.BrowserProcessId,"Проверка 例.scc");
            await Press(core,"#update-file");
            await select;
            await Until(core,@"return document.querySelector('#update-info').textContent.includes('Обновление отклонено') &&
                document.querySelector('#update-confirm').hidden && !document.querySelector('#update-file').files.length",
                "invalid-update-rejected");
            Lab.Assert(await Task.Run(()=>active.ReadStage())=="ready" && build.Length>12 &&
                build==await core.ExecuteScriptAsync("document.querySelector('#build-info').textContent"));
            Lab.Record("same-build-after-rejection");
        }

        async Task ProbeReceive(CoreWebView2 core, Channel active) {
            await Until(core,"return document.querySelector('#receive-center > summary')?.getClientRects().length>0","receiver");
            await Press(core,"#receive-center > summary");
            await Press(core,"#recipient");
            await Until(core,@"return !document.querySelector('#receive-form').hidden &&
                document.querySelector('#transfer-code').textContent.length>0","recipient-ready");
            var select=Lab.SelectInput(Handle,core.BrowserProcessId,"Перенос 例.sccmove");
            await Press(core,"#transfer-file");
            await select;
            await Until(core,"return document.querySelector('#transfer-file').files[0]?.name==='Перенос 例.sccmove'","transfer-chosen");
            await Press(core,"#receive-form button");
            var watch=Stopwatch.StartNew();
            while(await Task.Run(()=>active.ReadStage())!="ready") {
                if(watch.ElapsedMilliseconds>95000) throw new TimeoutException();
                await Task.Delay(350);
            }
            // Stage ready can precede the final check and transfer receipt.
            await Until(core,@"const status=document.querySelector('#transfer-status');
                return status && !status.hidden && status.textContent.startsWith('Перенос проверен.')",
                "received-in-wizard");
        }

        internal async Task SystemRun(CoreWebView2 core, Channel active) {
            await Until(core,"return document.readyState==='complete' && typeof window.sccTakeIntent==='function'","document");
            if (Lab.Mode=="center") {
                await ProbeReport(core,active);
                await ProbeExchange(core);
                await ProbeUpdate(core,active);
            } else if (Lab.Mode=="receive") {
                await ProbeReceive(core,active);
                Lab.Result=0;
                EndTest();
                return;
            } else if (Lab.Mode=="move") {
                await Until(core,"return document.querySelector('#download-center')?.getClientRects().length>0","retired");
                Lab.NextName="Перенос 例.sccmove";
                await Press(core,"#download-center");
                var watch=Stopwatch.StartNew();
                while(!File.Exists(Path.Combine(Lab.Root,"Перенос 例.sccmove")) && watch.ElapsedMilliseconds<25000)
                    await Task.Delay(150);
                Lab.Assert(File.Exists(Path.Combine(Lab.Root,"Перенос 例.sccmove")));
                Lab.Record("saved-transfer");
            } else {
                await Until(core,"return !!document.querySelector('#lan-heading') && !document.querySelector('#pairing').hidden","device");
            }
            var state=await Task.Run(()=>active.ReadStatus());
            SetStatus(state);
            await Permission(active,state);
            await ChangeStartup();
            Lab.Assert(Startup.Inspect()==Registration.Installed);
            await ChangeStartup();
            Lab.Assert(Startup.Inspect()==Registration.None);
            Lab.Record("switch");
            if (Program.Background) {
                Lab.Assert(!Visible && tray.Visible);
                tray.BalloonTipShown += delegate { Lab.Record("balloon-shown-event"); };
                Lab.Record("background");
            } else {
                Close();
                Lab.Assert(!Visible && !IsDisposed && tray.Visible && explained);
            }
            Lab.Record("hidden");
            var timer=Stopwatch.StartNew();
            if (Program.Background) {
                while(lastInvitation==null && timer.ElapsedMilliseconds<55000) await Task.Delay(150);
                Lab.Assert(lastInvitation!=null && lastInvitation==(Lab.Mode=="file" ? lastFile : lastFolder));
                CheckInvitation(active,state);
                while(notifying) await Task.Delay(100);
                Lab.Record("checked-again");
                if (Lab.Mode=="file") {
                    await Until(core,"return shareState?.direct?.phase === 'requested' && !document.querySelector('#peer-transfer').hidden","file-rendered");
                    Lab.Assert(await OpenInvitation());
                    Lab.Record("file-opened");
                    Hide();
                }
                timer.Restart();
                while(!File.Exists(Path.Combine(Lab.Root,"withdrawn")) && timer.ElapsedMilliseconds<25000)
                    await Task.Delay(100);
                Lab.Assert(File.Exists(Path.Combine(Lab.Root,"withdrawn")));
                while(await Task.Run(()=>active.Invitation())!=null && timer.ElapsedMilliseconds<46000)
                    await Task.Delay(120);
                Lab.Assert(await Task.Run(()=>active.Invitation())==null);
                Lab.Assert(!await OpenInvitation());
                Lab.Assert(lastInvitation!=null);
                Lab.Record("stale-notification");
            }
            while(!Visible && timer.ElapsedMilliseconds<15000) await Task.Delay(100);
            Lab.Assert(Visible && active == channel && !closing && Program.ProfileBusy());
            Lab.Record("restored");
            if (Lab.Mode=="center") {
                string marker=Path.Combine(Program.Home,"window-v1","background-shown");
                Lab.Assert(File.Exists(marker));
                using (File.Open(marker,FileMode.Open,FileAccess.Read,FileShare.Read)) {
                    Lab.SystemClose(Handle);
                    Lab.Assert(!Visible && !IsDisposed && tray.Visible && explained && Program.ProfileBusy());
                }
                ShowWindow();
                Lab.Assert(Visible && active==channel && !closing);
                Lab.Record("system-close-restored");
            }
            SetStatus(await Task.Run(()=>active.ReadStatus()));
            Lab.Answer(this,7);
            await RequestStop();
            Lab.Assert(!stopping && !exiting && Program.ProfileBusy());
            Lab.Record("declined-quit");
            if (Lab.Mode=="device") {
                Lab.Record("checking-wizard");
                await Press(core,"button[data-action=stop]");
                await Task.Delay(350);
                Lab.Assert(Lab.Prompts==1 && !stopping && Program.ProfileBusy());
                Lab.Record("wizard-stop-cancel");
                Lab.Result=0;
                await Press(core,"button[data-action=stop]");
                var deadline=Stopwatch.StartNew();
                while(!exiting && deadline.ElapsedMilliseconds < 17000) await Task.Delay(200);
                if (!exiting || Lab.Prompts!=2) { Lab.Result=1; throw new InvalidOperationException(); }
                return;
            }
            Lab.Answer(this,6);
            Lab.Result=0;
            await RequestStop();
            if(!exiting) { Lab.Result=1; throw new InvalidOperationException(); }
        }
    }
}
