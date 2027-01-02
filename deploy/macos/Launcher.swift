import AppKit

final class Launcher: NSObject, NSApplicationDelegate {
    private var starting = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        launch()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        launch()
        return false
    }

    private func launch() {
        // The portable launcher holds the profile lock. A second invocation opens
        // the existing loopback session and exits.
        guard !starting else { return }
        guard let resources = Bundle.main.resourceURL else {
            fail("Переустановите SCC из образа.")
            return
        }
        let volume = try? Bundle.main.bundleURL.resourceValues(forKeys: [.volumeIsReadOnlyKey])
        guard volume?.volumeIsReadOnly != true else {
            fail("Перетащите SCC в папку «Программы», извлеките образ и откройте установленное приложение.")
            return
        }

        let package = resources.appendingPathComponent("Portable")
        let child = Process()
        child.executableURL = package.appendingPathComponent("python/bin/python3.12")
        child.arguments = ["-I", "-B", "-S", resources.appendingPathComponent("startup.py").path]
        child.currentDirectoryURL = package
        child.standardInput = FileHandle.nullDevice
        child.standardOutput = FileHandle.nullDevice
        child.standardError = FileHandle.nullDevice

        let initialLaunch = primary == nil
        child.terminationHandler = { process in
            let status = process.terminationStatus
            DispatchQueue.main.async {
                if status != 0 {
                    self.fail("Проверьте, что SCC скопирован полностью, и повторите запуск.")
                } else if initialLaunch {
                    NSApplication.shared.terminate(nil)
                }
            }
        }
        do {
            try child.run()
            if initialLaunch {
                primary = child
                starting = true
                // Coalesce Finder's initial open/reopen events without delaying later opens.
                DispatchQueue.main.async { self.starting = false }
            }
        } catch {
            fail("Проверьте, что SCC скопирован полностью, и повторите запуск.")
        }
    }

    private var primary: Process?

    private func fail(_ message: String) {
        let alert = NSAlert()
        alert.messageText = "Не удалось открыть SCC"
        alert.informativeText = message
        alert.addButton(withTitle: "Закрыть")
        NSApplication.shared.activate(ignoringOtherApps: true)
        alert.runModal()
        NSApplication.shared.terminate(nil)
    }
}

let app = NSApplication.shared
let launcher = Launcher()
app.delegate = launcher
app.run()
