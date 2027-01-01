#if SCC_LAB
import AppKit
import Foundation
import WebKit

@MainActor
func checkSystemAccess(_ window: NSWindow, owner: Bool) async throws {
    guard let delegate = NSApp.delegate as? Desktop else { throw SystemFailure.changed }
    for operation in ["recovering", "transferring", "updating", "removing", "unknown"] {
        let state = SystemState(v: 1, stage: "ready", role: "center",
                                notification_owner: "core", operation: operation)
        guard !state.mutable else { throw SystemFailure.changed }
    }
    let kit = URL(fileURLWithPath: "/tmp/example/Portable")
    let entry = ["Label": "local.scc.launcher", "RunAtLoad": true,
                 "ProgramArguments": [kit.appendingPathComponent("python/bin/python3.12").path,
                                      "-I", "-B", "-S", kit.appendingPathComponent("launcher.py").path,
                                      "--background"]] as [String: Any]
    let sample = try PropertyListSerialization.data(fromPropertyList: entry, format: .xml, options: 0)
    guard LoginSetting.known(sample, kit: kit),
          !LoginSetting.known(sample, kit: kit.appendingPathComponent("different")),
          LoginSetting.setting == .blocked else { throw SystemFailure.changed }
    try await delegate.system.probe(window, owner: owner)
    if owner {
        try checkRequestIdentity()
        try await checkSaveDialog(window)
        try checkTransferPublication(laboratoryHome().resolvingSymlinksInPath())
    } else {
        // Navigation has no owner capability. Exercise it after the observer's
        // maintenance denial, separately from the owner's file operations.
        try await checkDeviceRequests(window)
    }
}

// No UNUserNotificationCenter or OS permission prompts in the lab.
private func checkRequestIdentity() throws {
    let id = UUID()
    let operation = id.uuidString.lowercased()
    let file = operation.replacingOccurrences(of: "-", with: "")
    func pending(_ phase: String, _ seconds: Int, _ direct: String? = nil) throws -> DeviceRequest? {
        var object: [String: Any] = ["phase": phase, "operation": operation, "expires": seconds]
        if let direct { object["direct"] = ["phase": "requested", "id": direct, "choice": "unused"] }
        return try DeviceRequest.pending(JSONSerialization.data(withJSONObject: object))
    }
    guard let folder = try pending("offered", 5), folder == .folder(id),
          let request = try pending("idle", 0, file), request == .file(file),
          try pending("offered", 0) == nil, try pending("cancelled", 10) == nil,
          try pending("idle", 0, "invalid") == nil, try pending("idle", 0, operation) == nil
    else { throw SystemFailure.changed }
    var history = RequestHistory()
    history.record(folder)
    guard !history.contains(request) else { throw SystemFailure.changed }
    history.record(request)
    guard history.contains(folder), history.contains(request), !history.contains(.folder(UUID())),
          folder.key == "folder:" + operation, request.key == "file:" + file
    else { throw SystemFailure.changed }
}

@MainActor
private func checkDeviceRequests(_ window: NSWindow) async throws {
    guard let lab = window.contentView as? WKWebView else { throw SystemFailure.changed }
    let id = UUID(uuidString: "4f136fd2-db7d-4909-8142-94791fd617b7")!
    let folder = try DesktopSystem.requestScript(.folder(id))
    let file = try DesktopSystem.requestScript(.file("01fedcba9876543201fedcba98765432"))
    let stale = try DesktopSystem.requestScript(.folder(UUID()))
    // Keep page state separate from the real account. Exercise the exact
    // production script with an explicit request key and a private DOM.
    let probe = """
        (() => {
            const container = document.createElement('div');
            const fixture = container.attachShadow({mode:'closed'});
            const section = document.createElement('section');
            section.textContent = 'SCC';
            fixture.append(section);
            document.body.append(container);
            try {
                return ((document) => {
                    const shareState = {phase:'offered', operation:'4f136fd2-db7d-4909-8142-94791fd617b7',
                                        direct:{phase:'requested', id:'01fedcba9876543201fedcba98765432'}};
                    section.id = 'sharing';
                    if (!\(folder) || \(stale)) return false;
                    section.id = 'peer-transfer';
                    if (!\(file)) return false;
                    section.hidden = true;
                    return !\(file);
                })(fixture);
            } finally { container.remove(); }
        })()
        """
    let result = try await lab.evaluateJavaScript(probe)
    guard result as? Bool == true else { throw SystemFailure.changed }
}

@MainActor
private func checkSaveDialog(_ window: NSWindow) async throws {
    let report = """
    Диагностика SCC
    Проверка · 2026-12-30T12:31:05.000Z

    База данных — работает
    Расписания — работает
    Уведомления — работает
    Копия по запросу — есть
    Копия перед обновлением — нет
    Очередь — пуста

    Устройства
    Доступны — 2
    Нет связи — 0
    Данные устарели — 0
    Ошибка проверки — 0
    Отключены — 0
    Состояние неизвестно — 0
    """
    guard DiagnosticReport.valid(report),
          !DiagnosticReport.valid(report + "\nextra"),
          !DiagnosticReport.valid(report.replacingOccurrences(of: "пуста", with: "/private")) else {
        throw SystemFailure.changed
    }
    let root = laboratoryHome().resolvingSymlinksInPath()
    let target = root.appendingPathComponent("Отчёт 例.txt")
    let panel = NSSavePanel()
    panel.directoryURL = root
    panel.nameFieldStringValue = target.lastPathComponent
    let cancel = Task { @MainActor in
        for _ in 0..<80 {
            if panel.isVisible {
                panel.cancel(nil)
                return true
            }
            try await Task.sleep(nanoseconds: 100_000_000)
        }
        panel.cancel(nil)
        return false
    }
    let response = await panel.beginSheetModal(for: window)
    guard try await cancel.value, response == .cancel,
          !FileManager.default.fileExists(atPath: target.path) else { throw SystemFailure.changed }
    let destination = try DiagnosticReport.Target(target)
    try destination.publish(report)
    do {
        try destination.publish(report.replacingOccurrences(of: "пуста", with: "ожидает запуска"))
        throw SystemFailure.denied
    } catch SystemFailure.changed {}
    guard try Data(contentsOf: target) == Data(report.utf8) else { throw SystemFailure.changed }
    let test = root.appendingPathComponent("original")
    try FileManager.default.createDirectory(at: test, withIntermediateDirectories: false)
    let replaced = try DiagnosticReport.Target(test.appendingPathComponent("sample.txt"))
    try FileManager.default.moveItem(at: test, to: root.appendingPathComponent("changed"))
    try FileManager.default.createDirectory(at: test, withIntermediateDirectories: false)
    do {
        try replaced.publish(report)
        throw SystemFailure.denied
    } catch SystemFailure.changed {}
}
// File operations only. The bytes are synthetic and never enter a center profile.
private func checkTransferPublication(_ root: URL) throws {
    let manager = FileManager.default
    let home = root.appendingPathComponent("sample-sender")
    let exports = root.appendingPathComponent("sample-exports")
    for folder in [home, exports] {
        try manager.createDirectory(at: folder, withIntermediateDirectories: false,
                                    attributes: [.posixPermissions: 0o700])
    }
    let input = home.appendingPathComponent("outgoing.sccmove")
    let output = exports.appendingPathComponent("Переезд 例.sccmove")
    let data = Data(repeating: 0x93, count: 700001)
    func write(_ bytes: Data) throws {
        try bytes.write(to: input, options: .atomic)
        try manager.setAttributes([.posixPermissions: 0o600], ofItemAtPath: input.path)
    }
    func denied(_ task: () throws -> Void) throws {
        do { try task() } catch is SystemFailure { return }
        throw SystemFailure.changed
    }
    try write(Data(count: 28))
    try denied { _ = try TransferSource(home: home) }
    try write(data)
    let archive = try TransferSource(home: home)
    try denied { _ = try TransferDestination(exports.appendingPathComponent("file.txt"), source: archive) }
    try denied { _ = try TransferDestination(home.appendingPathComponent("copy.sccmove"), source: archive) }
    do {
        let target = try TransferDestination(output, source: archive)
        try target.stage(archive)
        guard !manager.fileExists(atPath: output.path) else { throw SystemFailure.changed }
        try target.commit(archive)
        try denied { try target.commit(archive) }
    }
    guard try Data(contentsOf: output) == data else { throw SystemFailure.changed }
    try denied { _ = try TransferDestination(output, source: archive) }
    let conflict = exports.appendingPathComponent("conflict.sccmove")
    do {
        let target = try TransferDestination(conflict, source: archive)
        try target.stage(archive)
        try Data([42]).write(to: conflict)
        try denied { try target.commit(archive) }
        guard try Data(contentsOf: conflict) == Data([42]) else { throw SystemFailure.changed }
    }
    let other = exports.appendingPathComponent("other.sccmove")
    do {
        let target = try TransferDestination(other, source: archive)
        try target.stage(archive)
        try write(Data(repeating: 0x75, count: data.count))
        try denied { try target.commit(archive) }
    }
    let updated = try TransferSource(home: home)
    let moved = root.appendingPathComponent("moved-exports")
    do {
        let target = try TransferDestination(other, source: updated)
        try target.stage(updated)
        try manager.moveItem(at: exports, to: moved)
        try manager.createDirectory(at: exports, withIntermediateDirectories: false)
        try denied { try target.commit(updated) }
    }
    let names = try manager.contentsOfDirectory(atPath: moved.path)
    guard try manager.contentsOfDirectory(atPath: exports.path).isEmpty,
          Set(names) == Set([output.lastPathComponent, conflict.lastPathComponent]) else {
        throw SystemFailure.changed
    }
    try manager.removeItem(at: input)
    try manager.createSymbolicLink(at: input, withDestinationURL: moved.appendingPathComponent(output.lastPathComponent))
    try denied { _ = try TransferSource(home: home) }
}
#endif
