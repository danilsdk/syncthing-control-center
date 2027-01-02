import AppKit
import Darwin
import UserNotifications
import UniformTypeIdentifiers
import WebKit

@MainActor
final class DesktopSystem: NSObject, NSMenuDelegate {
    private let window: NSWindow
    private let home: URL
    private let reveal: () -> Void
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private let menu = NSMenu(title: "SCC")
    private let summary = NSMenuItem()
    private let login = NSMenuItem()
    private let finish = NSMenuItem()
    private let alerts = NSMenuItem()
    private weak var browser: WKWebView?
    private var access: SystemAccess?
    private var monitor: Task<Void, Never>?
    private var latest: SystemState?
    private var observed = Date.distantPast
    private var revision = UUID()
    private var busy = false
    private var exiting = false
    private var dialog: NSAlert?
    private var savePanel: NSSavePanel?
    private var notices: RequestNotice?

    init(window: NSWindow, home: URL, reveal: @escaping () -> Void) {
        self.window = window
        self.home = home
        self.reveal = reveal
        super.init()
    }

    private func add(_ entry: NSMenuItem, _ title: String, _ action: Selector) {
        entry.title = title
        entry.target = self
        entry.action = action
        menu.addItem(entry)
    }

    func install() -> Bool {
        menu.autoenablesItems = false
        menu.delegate = self
        summary.isEnabled = false
        menu.addItem(summary)
        menu.addItem(.separator())
        add(NSMenuItem(), "Открыть SCC", #selector(openApp))
        add(login, "Запускать при входе", #selector(changeLogin))
        add(alerts, "Уведомления о запросах…", #selector(enableNotices))
        menu.addItem(.separator())
        add(finish, "Завершить SCC…", #selector(quit))
        item.button?.title = "SCC"
        item.button?.toolTip = "Syncthing Control Center"
        item.menu = menu
        let commands = NSApp.mainMenu?.items.first?.submenu
        commands?.addItem(.separator())
        commands?.addItem(withTitle: "Завершить SCC…", action: #selector(quit), keyEquivalent: "q").target = self
        #if !SCC_LAB
        notices = RequestNotice { [weak self] operation in
            self?.openRequest(operation)
        }
        #endif
        updateMenu()
        return !LoginSetting.openedAtLogin
    }

    func prepare(_ config: WKWebViewConfiguration, connection: DesktopChannel) {
        DiagnosticBridge(self, origin: connection.origin).install(config.userContentController)
        TransferBridge(self, origin: connection.origin).install(config.userContentController)
        // A setup checkbox from an older local core would install a second launcher.
        let script = """
        (() => {
          if (self !== top || location.origin !== '\(connection.origin)' || location.pathname !== '/setup/') return;
          const replace = () => {
            const box = document.getElementById('auto');
            const label = document.getElementById('startup');
            const hint = document.getElementById('startup-hint');
            if (!box || !label || !hint) return;
            box.disabled = true;
            label.style.display = 'none';
            hint.textContent = 'Запуск при входе настраивается в меню SCC в строке меню macOS.';
          };
          document.addEventListener('DOMContentLoaded', replace, {once:true});
        })();
        """
        config.userContentController.addUserScript(WKUserScript(
            source: script, injectionTime: .atDocumentStart, forMainFrameOnly: true))
    }

    func attach(_ view: WKWebView, connection: DesktopChannel) {
        disconnect()
        browser = view
        let client = SystemAccess(connection, view, home: home)
        access = client
        monitor = Task { [weak self] in
            while !Task.isCancelled {
                let state = try? await client.status()
                guard let self, self.access === client, !Task.isCancelled else { return }
                self.latest = state
                self.observed = state == nil ? .distantPast : Date()
                self.updateMenu()
                if state?.stage == "paired", state?.role == "device", state?.operation == nil,
                   !self.window.isVisible, self.notices != nil {
                    let operation = try? await client.invitation()
                    guard self.access === client, !Task.isCancelled else { return }
                    if !self.window.isVisible, self.fresh?.stage == "paired" {
                        await self.notices?.publish(operation)
                    } else {
                        self.notices?.clear()
                    }
                } else {
                    self.notices?.clear()
                }
                try? await Task.sleep(nanoseconds: 2_000_000_000)
            }
        }
    }

    func cancelDialog() {
        revision = UUID()
        savePanel?.cancel(nil)
        if let sheet = dialog?.window, sheet.sheetParent === window {
            window.endSheet(sheet, returnCode: .cancel)
        }
    }

    func disconnect() {
        cancelDialog()
        monitor?.cancel()
        monitor = nil
        browser = nil
        access?.close()
        access = nil
        latest = nil
        observed = .distantPast
        notices?.clear()
        updateMenu()
    }

    private var fresh: SystemState? {
        let age = Date().timeIntervalSince(observed)
        return (0...6).contains(age) ? latest : nil
    }

    private func updateMenu() {
        let state = fresh
        summary.title = state?.label ?? "Нет свежего состояния"
        let allowed = !busy && state?.mutable == true
        finish.isEnabled = allowed || (access == nil && !busy)
        finish.title = access == nil ? "Закрыть окно запуска" : "Завершить SCC…"
        let setting = LoginSetting.setting
        login.isEnabled = allowed && setting != .blocked
        login.state = setting == .enabled ? .on : .off
        switch setting {
        case .approval: login.title = "Разрешить вход в настройках macOS…"
        case .legacy: login.title = "Перенести прежний автозапуск…"
        case .blocked: login.title = "Автозапуск недоступен"
        default: login.title = "Запускать при входе в macOS"
        }
        alerts.isEnabled = allowed && state?.role == "device" && notices != nil
        item.button?.toolTip = "SCC · " + summary.title
    }

    func menuWillOpen(_ menu: NSMenu) { updateMenu() }

    @objc private func openApp() { reveal() }

    private func explain(_ text: String) {
        reveal()
        guard window.attachedSheet == nil else { return }
        let alert = NSAlert()
        alert.messageText = "Syncthing Control Center"
        alert.informativeText = text
        alert.addButton(withTitle: "Понятно")
        dialog = alert
        alert.beginSheetModal(for: window) { [weak self] _ in self?.dialog = nil }
    }

    private func confirm(_ title: String, _ text: String, _ action: String) async -> Bool {
        reveal()
        guard window.attachedSheet == nil else { return false }
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = text
        alert.addButton(withTitle: "Отмена")
        alert.addButton(withTitle: action)
        dialog = alert
        let result = await alert.beginSheetModal(for: window)
        dialog = nil
        return result == .alertSecondButtonReturn
    }

    private func perform(_ action: @escaping (SystemAccess, SystemPermission, UUID) async throws -> Void) {
        guard !busy, let source = access, let state = fresh, state.mutable else {
            if !busy { explain("Дождитесь актуального состояния и завершения операции.") }
            return
        }
        let current = revision
        busy = true
        updateMenu()
        Task {
            defer { busy = false; updateMenu() }
            do {
                let permission = try await source.permission(state)
                guard access === source, current == revision else { return }
                try await action(source, permission, current)
            } catch {
                if current == revision {
                    explain("Действие не подтверждено. Проверьте права, состояние служб и повторите попытку.")
                }
            }
        }
    }

    @objc private func changeLogin() {
        let setting = LoginSetting.setting
        perform { [self] client, permission, request in
            let enable = setting != .enabled
            let title = enable ? "Запускать SCC при входе?" : "Отключить запуск при входе?"
            let text = setting == .legacy ?
                "После регистрации приложения SCC удалит прежнюю запись этого комплекта." :
                "Изменение относится только к текущей учётной записи macOS."
            guard await confirm(title, text, "Продолжить"),
                  try await client.permission(permission.state) == permission,
                  revision == request, access === client else { return }
            explain(try LoginSetting.apply(setting))
        }
    }

    @objc private func enableNotices() {
        perform { [self] client, permission, request in
            guard permission.state.role == "device", let notices else { return }
            let granted = try await notices.requestPermission()
            if revision == request, access === client {
                explain(granted ? "Запросы останутся доступны в SCC даже без показа уведомления." :
                        "Уведомления недоступны. Новые запросы будут видны в SCC.")
            }
        }
    }

    private func openRequest(_ operation: DeviceRequest) {
        reveal()
        guard let source = access, let view = browser, fresh?.stage == "paired" else { return }
        let current = revision
        Task {
            guard let active = try? await source.invitation(), active == operation,
                  let state = try? await source.status(), state.role == "device", state.stage == "paired",
                  state.mutable, revision == current, source === access, browser === view,
                  window.isVisible, window.attachedSheet == nil, source.showsWizard(view) else { return }
            _ = try? await view.evaluateJavaScript(Self.requestScript(operation))
        }
    }

    // A background web view may still be displaying a different operation.
    // Navigating to the matching section cannot grant consent.
    static func requestScript(_ operation: DeviceRequest) throws -> String {
        let key = String(decoding: try JSONEncoder().encode(operation.key), as: UTF8.self)
        return """
            (() => {
                if (typeof shareState === 'undefined' || !shareState || document.querySelector('dialog[open]')) return false;
                const expected = \(key);
                const file = expected.startsWith('file:');
                const match = file ? shareState.direct?.phase === 'requested' && 'file:' + shareState.direct.id === expected
                                   : shareState.phase === 'offered' && 'folder:' + shareState.operation === expected;
                const section = document.querySelector(file ? '#peer-transfer' : '#sharing');
                if (!match || !section || section.closest('[hidden]') || !section.getClientRects().length) return false;
                section.scrollIntoView();
                return true;
            })()
            """
    }

    func saveReport(_ view: WKWebView, id: String) async -> String {
        guard !busy, view === browser, window.isVisible, window.attachedSheet == nil,
              let source = access, let page = view.url, let state = fresh, state.center else { return "denied" }
        let current = revision
        busy = true
        defer {
            busy = false
            savePanel = nil
            if view === browser, window.isVisible { window.makeFirstResponder(view) }
            updateMenu()
        }
        func preview() async throws -> String {
            let value = try await view.callAsyncJavaScript(
                "return window.sccPreview(id)", arguments: ["id": id], in: nil, in: .page)
            guard let text = value as? String, DiagnosticReport.valid(text),
                  revision == current, source === access, window.isVisible,
                  view === browser, view.url == page else { throw SystemFailure.changed }
            return text
        }
        do {
            let text = try await preview()
            let permission = try await source.permission(state)
            guard try await preview() == text, window.attachedSheet == nil else { return "denied" }
            let panel = NSSavePanel()
            panel.title = "Сохранить отчёт SCC"
            panel.nameFieldStringValue = "Диагностика SCC.txt"
            panel.allowedContentTypes = [.plainText]
            panel.canCreateDirectories = true
            panel.message = "Выберите новое имя. SCC сохранит только показанный текст и оставит существующие файлы без изменений."
            savePanel = panel
            guard await panel.beginSheetModal(for: window) == .OK, let url = panel.url else {
                return "cancelled"
            }
            let target = try DiagnosticReport.Target(url)
            guard try await source.permission(state) == permission, try await preview() == text else { return "denied" }
            try target.publish(text)
            return "saved"
        } catch { return "denied" }
    }

    func saveTransfer(_ view: WKWebView) async -> String {
        guard !busy, view === browser, window.isVisible, window.attachedSheet == nil,
              let source = access, let page = view.url, page.path == "/setup" || page.path == "/setup/" else {
            return "denied"
        }
        let current = revision
        busy = true
        updateMenu()
        defer {
            busy = false
            savePanel = nil
            if view === browser, window.isVisible, window.attachedSheet == nil { window.makeFirstResponder(view) }
            updateMenu()
        }
        func connected() -> Bool {
            revision == current && view === browser && source === access && view.url == page &&
                !view.isLoading && window.isVisible && window.attachedSheet == nil
        }
        do {
            let state = try await source.status()
            guard state.stage == "retired", state.operation == nil else { throw SystemFailure.denied }
            let permission = try await source.permission(state)
            guard connected() else { return "cancelled" }
            let archive = try TransferSource(home: home)
            let panel = NSSavePanel()
            panel.title = "Сохранить защищённый файл переноса"
            panel.message = "Выберите новое имя. Оригинал останется на этом компьютере. Сохраните файл только для нового центра."
            panel.nameFieldStringValue = "SCC.sccmove"
            panel.canCreateDirectories = true
            panel.allowedContentTypes = [UTType(filenameExtension: "sccmove") ?? .data]
            savePanel = panel
            guard await panel.beginSheetModal(for: window) == .OK, let url = panel.url,
                  connected() else { return "cancelled" }
            let target = try TransferDestination(url, source: archive)
            guard try await source.permission(state) == permission, connected() else { throw SystemFailure.changed }
            try await Task.detached(priority: .userInitiated) { try target.stage(archive) }.value
            guard try await source.permission(state) == permission, connected() else { throw SystemFailure.changed }
            try target.commit(archive)
            explain("Файл переноса сохранён и проверен. Откройте его в мастере на новом компьютере.")
            return "saved"
        } catch {
            if connected() {
                explain("Сохранение не подтверждено. Проверьте доступ и свободное место. Выберите новое имя или другую папку и повторите.")
            }
            return "denied"
        }
    }

    func shouldTerminate() -> NSApplication.TerminateReply {
        if exiting || (access == nil && !busy) { return .terminateNow }
        quit()
        return .terminateCancel
    }

    private func stopped() -> Bool {
        var info = stat()
        guard lstat(home.appendingPathComponent("desktop.json").path, &info) != 0, errno == ENOENT else {
            return false
        }
        let fd = open(home.appendingPathComponent("instance.lock").path, O_RDWR | O_NOFOLLOW | O_CLOEXEC)
        guard fd >= 0 else { return errno == ENOENT }
        defer { Darwin.close(fd) }
        return flock(fd, LOCK_EX | LOCK_NB) == 0
    }

    @objc private func quit() {
        if access == nil, !busy {
            exiting = true
            NSApp.terminate(nil)
            return
        }
        perform { [self] client, permission, request in
            guard await confirm("Завершить SCC?",
                "Локальные службы и выполнение расписаний на этом компьютере остановятся. Чтобы оставить их включёнными, закройте только окно.", "Завершить"),
                request == revision, access === client else { return }
            try await client.stop(permission)
            for _ in 0..<90 {
                if stopped() {
                    exiting = true
                    NSApp.terminate(nil)
                    return
                }
                try await Task.sleep(nanoseconds: 200_000_000)
            }
            explain("Остановка служб не подтверждена. Проверьте состояние приложения.")
        }
    }

    #if SCC_LAB
    func probe(_ expected: NSWindow, owner: Bool) async throws {
        guard expected === window, let client = access, let browser, window.contentView === browser,
              menu.items.contains(finish), item.button != nil else { throw SystemFailure.changed }
        let state = try await client.status()
        guard state.center, state.mutable, state.operation == nil else { throw SystemFailure.changed }
        do {
            _ = try await client.permission(state)
            if !owner { throw SystemFailure.changed }
        } catch SystemFailure.denied {
            if owner { throw SystemFailure.denied }
        }
    }
    #endif
}
