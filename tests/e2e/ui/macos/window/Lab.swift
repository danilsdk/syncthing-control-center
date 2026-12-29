#if SCC_LAB
import AppKit
import Darwin
import WebKit

private let startTime = ProcessInfo.processInfo.systemUptime
private var started = false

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

private func record(_ event: String) {
    let ms = Int((ProcessInfo.processInfo.systemUptime - startTime) * 1000)
    print("\(event) \(ms)ms")
    fflush(stdout)
}

@MainActor
func laboratoryStarted(_ window: NSWindow) {
    record("window")
    guard window.isVisible else { exit(3) }
    DispatchQueue.main.asyncAfter(deadline: .now() + 140) { exit(4) }
}

@MainActor
func laboratoryCheck(_ view: WKWebView, _ window: NSWindow) {
    guard !started else { return }
    started = true
    let scenario = CommandLine.arguments[2]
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
        do {
            if scenario == "device" {
                try await until("device", choose("action=device"))
                try await until("invitation", "return document.body.innerText.includes('Подключение к центру')")
            } else if scenario == "broken" {
                try await until("center", choose("action=center"))
                try await until("skip", choose("source=skip"))
                try await until("recovery", "return !!document.querySelector('#recovery:not([hidden])')")
            } else if scenario == "resume" {
                try await until("login", "return location.pathname==='/' && !!document.querySelector('#root input[type=password]')")
            } else if scenario == "center" {
                try await until("center", choose("action=center"))
                try await until("managed", choose("source=managed"))
                let value = try String(contentsOf: labRoot().appendingPathComponent("lab"), encoding: .utf8)
                guard value.count == 48, value.allSatisfy({ $0.isHexDigit }) else { exit(2) }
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
                window.performClose(nil)
                guard !window.isVisible else { exit(6) }
                _ = NSApp.delegate?.applicationShouldHandleReopen?(NSApp, hasVisibleWindows: false)
                guard window.isVisible && window.contentView === view else { exit(7) }
                record("reactivated")
            } else { exit(2) }
            NSApp.terminate(nil)
        } catch { exit(8) }
    }
}
#endif
