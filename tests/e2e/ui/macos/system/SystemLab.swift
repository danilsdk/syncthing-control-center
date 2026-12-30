#if SCC_LAB
import AppKit
import Foundation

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
    if owner { try await checkSaveDialog(window) }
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
#endif
