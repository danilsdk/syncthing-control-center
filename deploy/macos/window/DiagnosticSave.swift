import AppKit
import Darwin
import Foundation
import UniformTypeIdentifiers
import WebKit

enum DiagnosticReport {
    private static let problems: Set<String> = [
        "Нет локальной сессии. Запустите SCC на компьютере центра и откройте панель из мастера.",
        "Центр ещё не готов. Проверьте запуск в мастере.",
        "Служба обслуживания недоступна. Проверьте базу и службы в мастере.",
        "Нет связи с мастером. Проверьте, запущен ли SCC, и повторите чтение.",
        "Не удалось проверить состояние центра. Повторите чтение."
    ]

    static func valid(_ text: String) -> Bool {
        guard text.utf8.count <= 6144 else { return false }
        let parts = text.components(separatedBy: "\n\n")
        let prefix = "Диагностика SCC\nПроверка · "
        guard parts.count == 3, parts[0].hasPrefix(prefix) else { return false }
        let stamp = String(parts[0].dropFirst(prefix.count))
        let date = ISO8601DateFormatter()
        date.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        guard let time = date.date(from: stamp), date.string(from: time) == stamp else { return false }
        let service = parts[1].components(separatedBy: "\n")
        if service.count == 2 {
            guard problems.contains(service[0]),
                  service[1] == "Службы, очередь и копии не проверены." else { return false }
        } else {
            let headings = ["База данных", "Расписания", "Уведомления",
                            "Копия по запросу", "Копия перед обновлением", "Очередь"]
            guard service.count == headings.count else { return false }
            for (index, label) in headings.enumerated() {
                let allowed = index < 3 ? ["работает", "нет ответа"] :
                    index < 5 ? ["есть", "нет", "архив недоступен"] : ["ожидает запуска", "пуста"]
                guard allowed.contains(where: { label + " — " + $0 == service[index] }) else { return false }
            }
        }
        let nodes = parts[2].components(separatedBy: "\n")
        let labels = ["Доступны", "Нет связи", "Данные устарели", "Ошибка проверки",
                      "Отключены", "Состояние неизвестно"]
        guard nodes.count == labels.count + 1, nodes.first == "Устройства" else { return false }
        for (index, label) in labels.enumerated() {
            let line = nodes[index + 1]
            let lead = label + " — "
            let digits = line.dropFirst(lead.count).utf8
            guard line.hasPrefix(lead), (1...9).contains(digits.count),
                  digits.allSatisfy({ (48...57).contains($0) }) else { return false }
        }
        return true
    }

    // Only publish a complete file under a new name. Never truncate a destination
    // or follow a replaced parent directory after the user chose it.
    struct Target {
        let url: URL
        private let device: dev_t
        private let inode: ino_t

        init(_ url: URL) throws {
            let path = url.deletingLastPathComponent().standardizedFileURL
            var info = stat()
            guard url.isFileURL, path.resolvingSymlinksInPath().path == path.path,
                  lstat(path.path, &info) == 0, (info.st_mode & S_IFMT) == S_IFDIR else {
                throw SystemFailure.changed
            }
            self.url = url
            device = info.st_dev
            inode = info.st_ino
        }

        func publish(_ text: String) throws {
            try DiagnosticReport.publish(text, to: url, device: device, inode: inode)
        }
    }

    private static func publish(_ text: String, to url: URL, device: dev_t, inode: ino_t) throws {
        guard valid(text), url.isFileURL, url.pathExtension.lowercased() == "txt",
              !url.lastPathComponent.hasPrefix(".") else { throw SystemFailure.denied }
        let parent = url.deletingLastPathComponent().standardizedFileURL
        guard parent.path == parent.resolvingSymlinksInPath().path else { throw SystemFailure.changed }
        let dir = open(parent.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        guard dir >= 0 else { throw SystemFailure.unavailable }
        defer { Darwin.close(dir) }
        var chosen = stat()
        guard fstat(dir, &chosen) == 0, chosen.st_dev == device, chosen.st_ino == inode else {
            throw SystemFailure.changed
        }
        let name = ".scc-" + UUID().uuidString
        let fd = openat(dir, name, O_CREAT | O_EXCL | O_RDWR | O_CLOEXEC | O_NOFOLLOW, mode_t(0o600))
        guard fd >= 0 else { throw SystemFailure.unavailable }
        defer { Darwin.close(fd); unlinkat(dir, name, 0) }
        let content = Data(text.utf8)
        let file = FileHandle(fileDescriptor: fd, closeOnDealloc: false)
        try file.write(contentsOf: content)
        try file.synchronize()
        try file.seek(toOffset: 0)
        guard try file.read(upToCount: content.count + 1) == content else { throw SystemFailure.unavailable }
        var original = stat(), current = stat(), source = stat(), entry = stat()
        guard fstat(dir, &original) == 0, lstat(parent.path, &current) == 0,
              current.st_dev == original.st_dev, current.st_ino == original.st_ino,
              fstat(fd, &source) == 0, fstatat(dir, name, &entry, AT_SYMLINK_NOFOLLOW) == 0,
              source.st_dev == entry.st_dev, source.st_ino == entry.st_ino,
              source.st_nlink == 1, source.st_size == content.count,
              linkat(dir, name, dir, url.lastPathComponent, 0) == 0 else { throw SystemFailure.changed }
    }
}

@MainActor
final class DiagnosticBridge: NSObject, WKScriptMessageHandlerWithReply {
    private weak var host: DesktopSystem?
    private let origin: String
    private var used = Set<String>()

    init(_ host: DesktopSystem, origin: String) {
        self.host = host
        self.origin = origin
    }

    func install(_ controller: WKUserContentController) {
        let script = """
        (() => {
          if (self !== top || location.origin !== '\(origin)' || location.pathname !== '/') return;
          const packages = Object.freeze({'windows-x64':'missing','macos-arm64':'missing'});
          Object.defineProperty(window,'sccDistribution',{value:Object.freeze({
            v:1, platform:'macos-arm64', signature:'unknown', packages
          })});
          let preview, clicked, request;
          const now = performance.now.bind(performance);
          document.addEventListener('click', event => {
            if (!event.isTrusted) return;
            preview = request = null;
            const button = event.target.closest('.diagnostic-preview[open] .actions button.primary');
            if (button) {
              preview = button.closest('dialog').querySelector('pre');
              clicked = now();
            }
          },true);
          Object.defineProperty(window,'sccPreview',{value:id => {
            if (!preview || !preview.isConnected || preview.dataset.sccReport !== id ||
                preview !== document.querySelector('.diagnostic-preview[open] pre[data-scc-report]') ||
                document.querySelectorAll('pre[data-scc-report]').length !== 1) return null;
            if (!request && now()-clicked <= 15000) request = id;
            return request === id ? preview.textContent : null;
          }});
        })();
        """
        controller.addUserScript(WKUserScript(source: script, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        controller.addScriptMessageHandler(self, contentWorld: .page, name: "scc")
    }

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        guard let host, let view = message.webView, message.frameInfo.isMainFrame,
              view.url?.absoluteString.components(separatedBy: "#").first == origin + "/",
              message.frameInfo.request.url?.absoluteString.components(separatedBy: "#").first == origin + "/",
              let fields = message.body as? [String: Any],
              let version = fields["v"] as? NSNumber, CFGetTypeID(version) != CFBooleanGetTypeID(),
              version == 1, let id = fields["id"] as? String,
              id.utf8.count == 32, id.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }),
              used.count < 4096, used.insert(id).inserted else {
            replyHandler(nil, "denied")
            return
        }
        func finish(_ status: String) {
            replyHandler(["v": 1, "id": id, "action": "result", "status": status], nil)
        }
        guard fields.count == 4, fields["action"] as? String == "save",
              fields["purpose"] as? String == "diagnostics" else {
            finish("denied")
            return
        }
        Task { finish(await host.saveReport(view, id: id)) }
    }
}
