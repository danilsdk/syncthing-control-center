import AppKit
import Darwin
import WebKit

private enum WindowError: Error { case unavailable }

@main
@MainActor
final class Desktop: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate {
    private let app = NSApplication.shared
    private let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1160, height: 760),
                                 styleMask: [.titled, .closable, .miniaturizable, .resizable],
                                 backing: .buffered, defer: false)
    private let label = NSTextField(labelWithString: "")
    private let retryButton = NSButton(title: "Повторить", target: nil, action: nil)
    private var browser: WKWebView?
    private var document = UUID()
    private var pendingPicker: NSOpenPanel?
    private var service: Process?
    private var channel: DesktopChannel?
    private var operation: Task<Void, Never>?
    private var attempt = UUID()
    private var crashes = 0
    #if SCC_SYSTEM
    lazy var system = DesktopSystem(window: window, home: home, reveal: { [weak self] in self?.reveal() })

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        #if SCC_LAB
        return .terminateNow
        #else
        return system.shouldTerminate()
        #endif
    }
    #endif

    private var home: URL {
        #if SCC_LAB
        return laboratoryHome()
        #else
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/SCC Local", isDirectory: true)
        #endif
    }

    static func main() {
        #if SCC_LAB
        laboratoryBegin()
        #endif
        let delegate = Desktop()
        let app = NSApplication.shared
        app.setActivationPolicy(.regular)
        app.delegate = delegate
        withExtendedLifetime(delegate) { app.run() }
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        window.title = "Syncthing Control Center"
        window.minSize = NSSize(width: 520, height: 430)
        window.center()
        window.delegate = self
        window.isReleasedWhenClosed = false
        retryButton.target = self
        retryButton.action = #selector(retry)
        retryButton.keyEquivalent = "\r"
        installMenu()
        #if SCC_SYSTEM
        if system.install() { reveal() }
        #else
        reveal()
        #endif
        #if SCC_LAB
        laboratoryStarted(window)
        #endif
        connect(launch: true)
    }

    private func installMenu() {
        let menu = NSMenu()
        let appItem = NSMenuItem()
        menu.addItem(appItem)
        let commands = NSMenu()
        commands.addItem(withTitle: "Открыть SCC", action: #selector(reveal), keyEquivalent: "0").target = self
        commands.addItem(withTitle: "Скрыть SCC", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        commands.addItem(withTitle: "Закрыть окно", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        appItem.submenu = commands
        let editItem = NSMenuItem()
        menu.addItem(editItem)
        let edit = NSMenu(title: "Правка")
        edit.addItem(withTitle: "Вырезать", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Скопировать", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Вставить", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Выбрать всё", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        app.mainMenu = menu
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        reveal()
        return false
    }

    @objc private func reveal() {
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.makeKeyAndOrderFront(nil)
        app.activate(ignoringOtherApps: true)
    }

    private func invalidatePicker() {
        document = UUID()
        let previous = pendingPicker
        pendingPicker = nil
        previous?.cancel(nil)
    }

    func webView(_ view: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        if view === browser {
            invalidatePicker()
            #if SCC_SYSTEM
            system.cancelDialog()
            #endif
        }
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        invalidatePicker()
        #if SCC_SYSTEM
        system.cancelDialog()
        #endif
        sender.orderOut(nil)
        return false
    }

    func applicationWillTerminate(_ notification: Notification) {
        invalidatePicker()
        #if SCC_SYSTEM
        system.disconnect()
        #endif
        operation?.cancel()
        channel?.close()
        browser?.stopLoading()
    }

    private func show(_ status: String, retry: Bool = false) {
        invalidatePicker()
        #if SCC_SYSTEM
        system.disconnect()
        #endif
        browser?.stopLoading()
        browser?.navigationDelegate = nil
        browser?.uiDelegate = nil
        browser = nil
        label.stringValue = status
        label.alignment = .center
        retryButton.isHidden = !retry
        let heading = NSTextField(labelWithString: "Syncthing Control Center")
        heading.font = .systemFont(ofSize: 24, weight: .semibold)
        let stack = NSStackView(views: [heading, label, retryButton])
        stack.orientation = .vertical
        stack.spacing = 18
        let content = NSView(frame: window.contentView?.bounds ?? .zero)
        window.contentView = content
        stack.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: content.centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: content.centerYAnchor)
        ])
    }

    @objc private func retry() {
        crashes = 0
        connect(launch: true)
    }

    private func startIfNeeded() throws {
        if service?.isRunning == true { return }
        let manager = FileManager.default
        if manager.fileExists(atPath: home.path) {
            try DesktopChannel.verifyHome(home)
            let path = home.appendingPathComponent("instance.lock").path
            let fd = open(path, O_RDWR | O_NOFOLLOW | O_CLOEXEC)
            if fd >= 0 {
                defer { Darwin.close(fd) }
                if flock(fd, LOCK_EX | LOCK_NB) != 0 { return }
            } else if errno != ENOENT { throw WindowError.unavailable }
        }
        let bundle = Bundle.main
        guard let resources = bundle.resourceURL,
              try bundle.bundleURL.resourceValues(forKeys: [.volumeIsReadOnlyKey]).volumeIsReadOnly == false
        else { throw WindowError.unavailable }
        let kit = resources.appendingPathComponent("Portable")
        let child = Process()
        child.currentDirectoryURL = kit
        child.executableURL = kit.appendingPathComponent("python/bin/python3.12")
        var arguments = ["-I", "-B", "-S", kit.appendingPathComponent("launcher.py").path, "--desktop"]
        #if SCC_LAB
        arguments += ["--isolated-profile", home.path]
        #endif
        child.arguments = arguments
        child.standardInput = FileHandle.nullDevice
        child.standardOutput = FileHandle.nullDevice
        child.standardError = FileHandle.nullDevice
        try child.run()
        service = child
    }

    private func connect(launch: Bool) {
        operation?.cancel()
        channel?.close()
        channel = nil
        attempt = UUID()
        let current = attempt
        show(launch ? "Запускаем приложение…" : "Восстанавливаем соединение…")
        operation = Task { [weak self] in
            guard let self else { return }
            do {
                if launch { try startIfNeeded() }
                let end = ContinuousClock.now.advanced(by: .seconds(35))
                while ContinuousClock.now < end {
                    try Task.checkCancellation()
                    if var candidate = try? DesktopChannel(home: home) {
                        do {
                            try await candidate.connect()
                            let stage = try await candidate.stage(home: home)
                            try Task.checkCancellation()
                            channel = candidate
                            try await openWindow(candidate, stage: stage)
                            try await monitor(candidate, initial: stage)
                            return
                        } catch {
                            candidate.close()
                            if channel != nil { throw error }
                        }
                    }
                    try await Task.sleep(nanoseconds: 200_000_000)
                }
                throw WindowError.unavailable
            } catch {
                guard current == attempt, !Task.isCancelled else { return }
                if channel != nil && browser != nil {
                    connect(launch: false)
                } else {
                    show("Нет связи с приложением. Повторите подключение.", retry: true)
                }
            }
        }
    }

    private func openWindow(_ connection: DesktopChannel, stage: String) async throws {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        guard let port = URL(string: connection.origin)?.port else { throw WindowError.unavailable }
        let filter = "^http://127[.]0[.]0[.]1:" + String(port) + "/"
        let rules: [[String: [String: String]]] = [
            ["trigger": ["url-filter": ".*"], "action": ["type": "block"]],
            ["trigger": ["url-filter": filter], "action": ["type": "ignore-previous-rules"]]
        ]
        let encoded = try JSONSerialization.data(withJSONObject: rules)
        guard let url = URL(string: connection.origin + (stage == "ready" ? "/" : "/setup/")),
              let list = try await WKContentRuleListStore.default().compileContentRuleList(
                forIdentifier: "SCC.OnlyLocal", encodedContentRuleList: String(decoding: encoded, as: UTF8.self))
        else { throw WindowError.unavailable }
        config.userContentController.add(list)
        #if SCC_SYSTEM
        system.prepare(config, connection: connection)
        #endif
        let header = "scc_window=\(connection.access); Path=/; SameSite=Strict; HttpOnly"
        guard let cookie = HTTPCookie.cookies(withResponseHeaderFields: ["Set-Cookie": header], for: url).first,
              cookie.isHTTPOnly, cookie.isSessionOnly, cookie.domain == "127.0.0.1" else {
            throw WindowError.unavailable
        }
        await config.websiteDataStore.httpCookieStore.setCookie(cookie)
        try Task.checkCancellation()
        let view = WKWebView(frame: window.contentView?.bounds ?? .zero, configuration: config)
        view.navigationDelegate = self
        view.uiDelegate = self
        view.allowsBackForwardNavigationGestures = false
        browser = view
        #if SCC_SYSTEM
        system.attach(view, connection: connection)
        #endif
        window.contentView = view
        window.makeFirstResponder(view)
        view.load(URLRequest(url: url))
        #if SCC_LAB
        laboratoryCheck(view, window)
        #endif
    }

    private func monitor(_ connection: DesktopChannel, initial: String) async throws {
        var resuming = !["ready", "choose", "owner", "source"].contains(initial)
        while !Task.isCancelled {
            try await Task.sleep(nanoseconds: 2_000_000_000)
            let stage = try await connection.stage(home: home)
            try Task.checkCancellation()
            if ["choose", "owner", "source"].contains(stage) { resuming = false }
            if resuming && stage == "ready", let url = URL(string: connection.origin + "/") {
                resuming = false
                browser?.load(URLRequest(url: url))
            }
        }
    }

    func webView(_ view: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        let allowed = view === browser && action.targetFrame?.isMainFrame == true &&
            channel?.allows(action.request.url, navigation: true) == true && !action.shouldPerformDownload
        decisionHandler(allowed ? .allow : .cancel)
    }

    func webView(_ view: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let allowed = view === browser && response.isForMainFrame &&
            response.response.mimeType == "text/html" &&
            channel?.allows(response.response.url, navigation: true) == true
        decisionHandler(allowed ? .allow : .cancel)
    }

    func webViewWebContentProcessDidTerminate(_ view: WKWebView) {
        guard view === browser else { return }
        crashes += 1
        if crashes <= 2 { connect(launch: false) }
        else {
            operation?.cancel()
            show("Окно остановлено. Службы могут продолжать работу.", retry: true)
        }
    }

    func webView(_ view: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        guard view === browser, window.isVisible, pendingPicker == nil, window.attachedSheet == nil,
              frame.isMainFrame, !parameters.allowsMultipleSelection, !parameters.allowsDirectories,
              channel?.allows(frame.request.url, navigation: true) == true,
              let page = view.url, channel?.allows(page, navigation: true) == true
        else { completionHandler(nil); return }
        let request = document
        let chooser = NSOpenPanel()
        pendingPicker = chooser
        chooser.canChooseDirectories = false
        chooser.resolvesAliases = false
        chooser.allowsMultipleSelection = false
        chooser.beginSheetModal(for: window) { [weak self] result in
            guard let self, self.pendingPicker === chooser else { completionHandler(nil); return }
            self.pendingPicker = nil
            guard self.document == request, self.window.isVisible, view === self.browser,
                  view.url == page, self.channel?.allows(page, navigation: true) == true
            else { completionHandler(nil); return }
            self.window.makeFirstResponder(view)
            guard result == .OK, chooser.urls.count == 1, let url = chooser.url, url.isFileURL,
                  let attributes = try? url.resourceValues(forKeys: [
                      .isRegularFileKey, .isSymbolicLinkKey, .isAliasFileKey, .isReadableKey
                  ]), attributes.isRegularFile == true, attributes.isReadable == true,
                  attributes.isSymbolicLink == false, attributes.isAliasFile == false
            else { completionHandler(nil); return }
            completionHandler([url])
        }
        #if SCC_LAB
        laboratoryCancelPicker(chooser)
        #endif
    }
}
