#if SCC_LAB
import AppKit
import Darwin
import WebKit

// Compiled only in the temporary peer test bundle. No production menu or profile.
private var started = false

private func context() -> (URL, String) {
    let args = CommandLine.arguments
    guard args.count == 3, ["center", "device"].contains(args[2]) else { exit(2) }
    let root = URL(fileURLWithPath: args[1]).resolvingSymlinksInPath()
    let temp = FileManager.default.temporaryDirectory.resolvingSymlinksInPath()
    let home = root.appendingPathComponent(args[2])
    guard root.deletingLastPathComponent().path == temp.path,
          root.lastPathComponent.range(of: "^scc-peer-test-[a-f0-9]{32}$", options: .regularExpression) != nil,
          home.path == home.resolvingSymlinksInPath().path,
          FileManager.default.fileExists(atPath: root.appendingPathComponent("lab").path),
          FileManager.default.fileExists(atPath: home.appendingPathComponent("desktop.json").path)
    else { exit(2) }
    return (home, args[2])
}

func laboratoryHome() -> URL { context().0 }
func laboratoryBegin() { _ = context() }

@MainActor
func laboratoryStarted(_ window: NSWindow) {
    guard window.isVisible else { exit(3) }
    DispatchQueue.main.asyncAfter(deadline: .now() + 210) { exit(4) }
}

@MainActor
func laboratoryCancelPicker(_ chooser: NSOpenPanel) {
    // The test profiles allow demo paths only. No WebKit file input is expected.
    chooser.cancel(nil)
    exit(6)
}

private func record(_ event: String) {
    print("peer-\(context().1) \(event)")
    fflush(stdout)
}

// A click on a read-only check is not evidence that the source is ready.
// Never click a picker, a confirmation or a status action in this probe.
private let sourceProbe = """
(canRead => {
    const buttons = [...document.querySelectorAll('.peer-files button')];
    const find = label => buttons.find(el => el.innerText.trim() === label &&
        el.getClientRects().length && !el.disabled);
    if (find('Отправить файл на устройство') && find('Обновить список')) return 'ready';
    const read = find('Проверить источник');
    if (!canRead || !read) return 'waiting';
    read.click();
    return 'checked';
})
"""

@MainActor
func laboratoryCheck(_ view: WKWebView, _ window: NSWindow) {
    if started { return }
    started = true
    let center = context().1 == "center"
    let panel = center ? ".peer-files" : "#peer-content"
    Task {
        func until(_ event: String, _ script: String, attempts: Int = 320) async throws {
            for _ in 0..<attempts {
                if let ready = try? await view.evaluateJavaScript("(()=>{\(script)})()") as? Bool, ready {
                    record(event)
                    return
                }
                try await Task.sleep(nanoseconds: 200_000_000)
            }
            record("timeout-" + event)
            exit(5)
        }

        func click(_ label: String, _ event: String, attempts: Int = 320) async throws {
            try await until(event, """
                const b=[...document.querySelectorAll('\(panel) button')]
                    .find(el=>el.innerText.trim()==='\(label)' && el.getClientRects().length);
                if (!b || b.disabled) return false;
                b.click();return true;
                """, attempts: attempts)
        }

        func check(_ label: String, _ event: String) async throws {
            try await until(event, "return document.querySelector('\(panel)')?.innerText.includes('\(label)');")
        }

        func readSource(_ event: String) async throws {
            var reads = 0
            var next = ContinuousClock.now
            for _ in 0..<320 {
                let canRead = reads < 4 && ContinuousClock.now >= next
                let script = sourceProbe + (canRead ? "(true)" : "(false)")
                let state = try? await view.evaluateJavaScript(script) as? String
                if state == "ready" && reads > 0 {
                    print("lookup \(event) \(reads)")
                    record(event)
                    return
                }
                if state == "checked" {
                    reads += 1
                    next = ContinuousClock.now.advanced(by: .seconds(3))
                }
                try await Task.sleep(nanoseconds: 200_000_000)
            }
            record("timeout-" + event)
            exit(5)
        }

        do {
            if center {
                guard let password = readLine(), password.utf8.count == 48,
                      password.allSatisfy({ $0.isHexDigit }),
                      let line = readLine(), let copy = UUID(uuidString: line)?.uuidString.lowercased()
                else { exit(7) }
                try await until("login", """
                    const form = document.querySelector('#root form');
                    if (!form?.querySelector('input[name=password]')) return false;
                    const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
                    for (const [name,text] of [['username','admin'],['password','\(password)']]) {
                        const field = form.elements.namedItem(name);
                        set.call(field,text);
                        field.dispatchEvent(new Event('input',{bubbles:true}));
                    }
                    form.requestSubmit();return true;
                    """)
                try await until("folder", """
                    if (!document.querySelector('#root .mast nav') || !document.body.innerText.includes('admin'))
                        return false;
                    location.hash='#/files/\(copy)';return true;
                    """)
                try await readSource("source")
                try await click("Отправить файл на устройство", "choose")
                try await check("Пример.txt", "preview")
                try await click("Запросить согласие", "request")
                try await check("записан и прочитан", "written")
                try await click("Готово", "done")
                try await readSource("list")
                try await until("version", """
                    if (document.querySelector('.peer-files option')?.textContent.includes('Пример.txt')) return true;
                    const b=[...document.querySelectorAll('.peer-files button')]
                        .find(el=>el.innerText.trim()==='Обновить список');
                    if (b && !b.disabled && Date.now()-(window.lastRefresh || 0)>2000) {
                        window.lastRefresh=Date.now(); b.click();
                    }
                    return false;
                    """, attempts: 430)
                try await click("Получить копию в другую папку", "fetch")
                try await check("download-demo", "directory")
                try await click("Запросить согласие", "accept")
                try await check("Копия сохранена", "saved")
                _ = try await view.evaluateJavaScript("window.peerBeforeReload = true")
                view.reload()
                try await until("restored", """
                    return !window.peerBeforeReload &&
                        document.querySelector('.peer-files')?.innerText.includes('Копия сохранена');
                    """)
            } else {
                try await check("Пример.txt", "offer")
                try await click("Разрешить одну запись", "allow")
                try await check("добавлен в эту папку", "written")
                try await click("Передать эту версию", "read", attempts: 600)
                try await check("подтвердил сохранение", "receipt")
            }
            record("passed")
            NSApp.terminate(nil)
        } catch { exit(8) }
    }
}
#endif
