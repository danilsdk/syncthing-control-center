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
}
#endif
