#if SCC_LAB
import AppKit
import Darwin
import WebKit

private var startTime: TimeInterval = 0
private var connections = 0
private var firstOrigin: String?

func laboratoryBegin() { startTime = ProcessInfo.processInfo.systemUptime }

private func labRoot() -> URL {
    let args = CommandLine.arguments
    guard args.count == 3 else { exit(2) }
    let root = URL(fileURLWithPath: args[1]).resolvingSymlinksInPath()
    let temp = FileManager.default.temporaryDirectory.resolvingSymlinksInPath()
    guard root.deletingLastPathComponent().path == temp.path,
          root.lastPathComponent.hasPrefix("scc-window-"),
          FileManager.default.fileExists(atPath: root.appendingPathComponent("lab").path) else { exit(2) }
    return root
}

func laboratoryHome() -> URL { labRoot().appendingPathComponent("profile") }

private func record(_ event: String, since: TimeInterval = startTime) {
    let ms = Int((ProcessInfo.processInfo.systemUptime - since) * 1000)
    print("\(event) \(ms)ms")
    fflush(stdout)
}

@MainActor
func laboratoryCancelPicker(_ chooser: NSOpenPanel) {
    // Cancel only the sheet supplied by this lab's WKUIDelegate.
    Task {
        for _ in 0..<80 {
            if chooser.isVisible {
                record("file-dialog")
                chooser.cancel(nil)
                return
            }
            try await Task.sleep(nanoseconds: 100_000_000)
        }
        record("timeout-file-dialog")
        exit(14)
    }
}

@MainActor
private func sendKey(_ key: String, code: UInt16, to window: NSWindow) {
    for kind in [NSEvent.EventType.keyDown, .keyUp] {
        guard let event = NSEvent.keyEvent(with: kind, location: .zero, modifierFlags: [],
            timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber,
            context: nil, characters: key, charactersIgnoringModifiers: key,
            isARepeat: false, keyCode: code) else { exit(15) }
        window.sendEvent(event)
    }
}

@MainActor
func laboratoryStarted(_ window: NSWindow) {
    record("window")
    guard window.isVisible else { exit(3) }
    DispatchQueue.main.asyncAfter(deadline: .now() + 140) { exit(4) }
}

@MainActor
private func checkWindowContext(_ view: WKWebView, origin: String, step: Int) async throws {
    // Read the current descriptor without opening a second window session.
    let active = try DesktopChannel(home: laboratoryHome())
    defer { active.close() }
    guard active.origin == origin, !view.configuration.websiteDataStore.isPersistent,
          active.allows(view.url, navigation: true),
          active.allows(URL(string: origin + "/setup/"), navigation: true),
          !active.allows(URL(string: origin + "/_desktop/context"), navigation: true),
          !active.allows(URL(string: origin + "/?page=other"), navigation: true),
          !active.allows(URL(string: "about:blank"), navigation: true),
          !active.allows(URL(string: "file:///"), navigation: true)
    else { exit(16) }
    if step == 3 {
        guard let old = firstOrigin, old != origin,
              !active.allows(URL(string: old + "/"), navigation: true)
        else { exit(17) }
        record("previous-port-denied")
    }

    // Step 2 has the same origin as step 1. Changing the port alone cannot
    // explain a missing localStorage marker or the loss of this test cookie.
    let isolated = try await view.evaluateJavaScript("""
        (() => {
            const key = 'scc_lab_window';
            const marked = () => document.cookie.split(';').some(c => c.trim().startsWith(key+'='));
            if (localStorage.getItem(key) !== null || marked()) return false;
            localStorage.setItem(key, 'active');
            document.cookie = key + '=active; Path=/; SameSite=Strict';
            return localStorage.getItem(key) === 'active' && marked();
        })()
        """)
    guard isolated as? Bool == true else { exit(18) }
    record("isolated-store")
}

@MainActor
func laboratoryCheck(_ view: WKWebView, _ window: NSWindow) {
    connections += 1
    let step = connections
    let scenario = CommandLine.arguments[2]
    guard step == 1 || (scenario == "reconnect" && step <= 3) else { exit(9) }
    Task {
        func until(_ event: String, _ script: String) async throws {
            for _ in 0..<350 {
                if let ready = try? await view.evaluateJavaScript("(()=>{\(script)})()") as? Bool, ready {
                    record(event)
                    return
                }
                try await Task.sleep(nanoseconds: 160_000_000)
            }
            record("timeout-" + event)
            exit(5)
        }

        func choose(_ selector: String) -> String {
            "const b=document.querySelector('[data-\(selector)]');if(!b||!b.getClientRects().length||b.disabled)return false;b.click();return true;"
        }

        func password(_ name: String) throws -> String {
            let value = try String(contentsOf: labRoot().appendingPathComponent(name), encoding: .utf8)
            guard value.utf8.count == 48, value.allSatisfy({ $0.isHexDigit }) else { exit(2) }
            return value
        }

        let login = "return location.pathname==='/' && !!document.querySelector('#root input[type=password]') && !document.cookie.includes('scc_window')"
        do {
            if scenario == "device" {
                try await until("device", choose("action=device"))
                try await until("invitation", "return document.body.innerText.includes('Подключение к центру')")
            } else if scenario == "broken" {
                try await until("center", choose("action=center"))
                try await until("skip", choose("source=skip"))
                try await until("recovery", "return !!document.querySelector('#recovery:not([hidden])')")
            } else if scenario == "resume" {
                try await until("login", login)
            } else if scenario == "reconnect" {
                try await until("login-\(step)", login)
                guard window.contentView === view, window.isVisible,
                      let origin = try await view.evaluateJavaScript("location.origin") as? String
                else { exit(10) }
                try await checkWindowContext(view, origin: origin, step: step)
                if step == 1 {
                    // Exercise the real delegate recovery path without killing any shared WebKit process.
                    firstOrigin = origin
                    record("termination-callback")
                    view.navigationDelegate?.webViewWebContentProcessDidTerminate?(view)
                    return
                }
                if step == 2 {
                    guard firstOrigin == origin else { exit(11) }
                    record("view-restored")
                    let marker = labRoot().appendingPathComponent("restart").path
                    let end = ContinuousClock.now.advanced(by: .seconds(15))
                    while !FileManager.default.fileExists(atPath: marker) {
                        if ContinuousClock.now >= end { exit(12) }
                        try await Task.sleep(nanoseconds: 100_000_000)
                    }
                    let value = try password("lab")
                    _ = try await view.evaluateJavaScript("""
                        void (async () => {
                          const login = await fetch('/api/auth/login', {
                            method:'POST', headers:{'Content-Type':'application/json'},
                            body:JSON.stringify({login:'demoowner', password:'\(value)'})
                          });
                          if (!login.ok) return;
                          const {csrf_token} = await login.json();
                          await fetch('/setup/stop', {method:'POST', body:'{}', headers:{
                            'Content-Type':'application/json', 'X-SCC-Setup':'desktop-v1',
                            'X-CSRF-Token':csrf_token
                          }});
                        })()
                        """)
                    return
                }
                guard firstOrigin != origin else { exit(13) }
                record("new-port")
            } else if scenario == "observer" {
                let value = try password("reader")
                try await until("reader-login", """
                    const form = document.querySelector('#root form');
                    if (!form?.querySelector('input[name=password]')) return false;
                    const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
                    for (const [name,text] of [['username','demoreader'],['password','\(value)']]) {
                        const input = form.elements.namedItem(name);
                        set.call(input,text);
                        input.dispatchEvent(new Event('input',{bubbles:true}));
                    }
                    form.requestSubmit();return true;
                    """)
                try await until("reader-panel", """
                    return document.body.innerText.includes('demoreader') &&
                        !document.querySelector('dialog.desktop-settings, details.maintenance') &&
                        !!document.querySelector('a[href^="#/folders/"]');
                    """)
                _ = try await view.evaluateJavaScript("""
                    void (async () => {
                        const me = await (await fetch('/api/auth/me')).json();
                        const headers = {'X-SCC-Setup':'desktop-v1','X-CSRF-Token':me.csrf_token};
                        const maintenance = await fetch('/setup/maintenance', {headers});
                        const stop = await fetch('/setup/stop', {method:'POST',headers});
                        window.denied = !!me.csrf_token && [maintenance,stop].every(
                            r => r.status === 403 && r.headers.get('X-SCC-Observer') === '1');
                    })()
                    """)
                try await until("observer-denied", "return window.denied === true")
                #if SCC_SYSTEM
                try await checkSystemAccess(window, owner: false)
                record("menu-observer-denied")
                #endif
            } else if scenario == "center" {
                try await until("center", choose("action=center"))
                try await until("managed", choose("source=managed"))
                let value = try password("lab")
                window.makeFirstResponder(view)
                try await until("login-field", """
                    const field=document.querySelector('#login');
                    if (!field?.getClientRects().length || field.disabled) return false;
                    field.value=''; field.focus(); return document.activeElement===field;
                    """)
                sendKey("s", code: 1, to: window)
                try await until("keyboard-input", "return document.querySelector('#login')?.value==='s'")
                sendKey("\t", code: 48, to: window)
                try await until("keyboard-focus", "return document.activeElement?.id==='password'")
                try await until("owner", """
                    const b=document.querySelector('#owner button');
                    if(!b||!b.getClientRects().length||b.disabled)return false;
                    document.querySelector('#login').value='demoowner';
                    document.querySelector('#password').value='\(value)';b.click();return true;
                    """)
                try await until("panel", "return location.pathname==='/' && !!document.querySelector('.mast nav') && !document.cookie.includes('scc_window')")
                try await until("devices", """
                    const item=document.querySelector('.mast nav a[href*="devices"]');
                    if(!item)return false;item.click();return true;
                    """)
                try await until("devices-active", "return location.hash.includes('/devices')")
                // No paths or file contents are injected. WebKit opens the
                // real sheet and reports cancellation to the originating input.
                try await until("file-field", """
                    const input=document.getElementById('lab-file') || document.createElement('input');
                    input.type='file'; input.id='lab-file'; input.accept='.scc';
                    input.style.cssText='position:fixed;top:24px;left:24px;z-index:10000';
                    input.oncancel=()=>{input.dataset.cancelled='yes'};
                    document.body.appendChild(input); input.focus();
                    return document.activeElement===input;
                    """)
                sendKey(" ", code: 49, to: window)
                try await until("file-cancelled", """
                    const input=document.getElementById('lab-file');
                    if (input?.dataset.cancelled!=='yes' || input.files.length!==0) return false;
                    input.remove(); return true;
                    """)
                let original = window.contentLayoutRect.size
                window.setContentSize(NSSize(width: 720, height: 560))
                view.pageZoom = 1.25
                try await until("zoom", "return innerWidth < 650 && !!document.querySelector('.mast nav')")
                view.pageZoom = 1
                window.setContentSize(original)
                try await until("resize", "return innerWidth > 700 && !!document.querySelector('.mast nav')")
                try await until("settings", """
                    const button = [...document.querySelectorAll('button')].find(
                        item => item.textContent.trim() === 'Настройки');
                    if (!button || button.disabled) return false;
                    button.click(); return true;
                    """)
                try await until("focus", """
                    const select = document.querySelector('dialog.desktop-settings[open] select');
                    if (!select || select.value !== 'system') return false;
                    select.focus();
                    if (document.activeElement !== select) return false;
                    select.value = 'light';
                    select.dispatchEvent(new Event('change', {bubbles:true}));
                    return true;
                    """)
                try await until("theme-saved", """
                    if (document.documentElement.dataset.desktopTheme !== 'light') return false;
                    if (window.savedTheme) return true;
                    if (!window.readingTheme) {
                        window.readingTheme = true;
                        fetch('/_desktop/preferences', {cache:'no-store'}).then(async response => {
                            window.savedTheme = response.ok && (await response.json()).theme === 'light';
                        }).finally(() => window.readingTheme = false);
                    }
                    return false;
                    """)
                #if SCC_SYSTEM
                try await checkSystemAccess(window, owner: true)
                record("menu-owner")
                #endif
                for _ in 0..<10 {
                    window.performClose(nil)
                    guard !window.isVisible else { exit(6) }
                    let since = ProcessInfo.processInfo.systemUptime
                    _ = NSApp.delegate?.applicationShouldHandleReopen?(NSApp, hasVisibleWindows: false)
                    guard window.isVisible && window.contentView === view else { exit(7) }
                    record("reactivated", since: since)
                }
            } else { exit(2) }
            NSApp.terminate(nil)
        } catch { exit(8) }
    }
}
#endif
