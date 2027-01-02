import AppKit
import Carbon
import Darwin
import ServiceManagement

@MainActor
enum LoginSetting {
    static var openedAtLogin: Bool {
        #if SCC_LAB
        return false
        #else
        let event = NSAppleEventManager.shared().currentAppleEvent
        return event?.eventID == AEEventID(kAEOpenApplication) &&
            event?.paramDescriptor(forKeyword: AEKeyword(keyAEPropData))?.enumCodeValue ==
                OSType(keyAELaunchedAsLogInItem)
        #endif
    }

    private static let legacy = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/LaunchAgents/local.scc.launcher.plist")

    // Match only the historical launcher in this exact bundle. A different
    // path, owner, extra plist keys or a symlink is a conflict, not a migration.
    static func known(_ data: Data, kit: URL) -> Bool {
        guard let value = try? PropertyListSerialization.propertyList(from: data, format: nil),
              let plist = value as? [String: Any], plist.count == 3,
              plist["Label"] as? String == "local.scc.launcher",
              plist["RunAtLoad"] as? Bool == true,
              let args = plist["ProgramArguments"] as? [String] else { return false }
        let base = [kit.appendingPathComponent("python/bin/python3.12").path, "-I", "-B", "-S",
                    kit.appendingPathComponent("launcher.py").path, "--background"]
        return args == base || args == base + ["--desktop"]
    }

    private static func previous() throws -> Data? {
        var info = stat()
        if lstat(legacy.path, &info) != 0 {
            if errno == ENOENT { return nil }
            throw SystemFailure.unavailable
        }
        guard let kit = Bundle.main.resourceURL?.appendingPathComponent("Portable"),
              legacy.resolvingSymlinksInPath().path == legacy.path,
              (info.st_mode & S_IFMT) == S_IFREG, info.st_uid == getuid(),
              info.st_nlink == 1, info.st_size > 0, info.st_size < 16384 else {
            throw SystemFailure.denied
        }
        let data = try Data(contentsOf: legacy)
        guard known(data, kit: kit) else { throw SystemFailure.denied }
        return data
    }

    enum Setting: Equatable { case off, enabled, legacy, approval, blocked }

    static var setting: Setting {
        #if SCC_LAB
        return .blocked
        #else
        do {
            let old = try previous()
            switch SMAppService.mainApp.status {
            case .requiresApproval: return .approval
            case .enabled: return old == nil ? .enabled : .legacy
            case .notRegistered: return old == nil ? .off : .legacy
            default: return .blocked
            }
        } catch { return .blocked }
        #endif
    }

    static func apply(_ expected: Setting) throws -> String {
        #if SCC_LAB
        throw SystemFailure.denied
        #else
        guard expected == setting else { throw SystemFailure.changed }
        let service = SMAppService.mainApp
        switch expected {
        case .approval:
            SMAppService.openSystemSettingsLoginItems()
            return "Проверьте разрешение для SCC в настройках входа macOS."
        case .off, .legacy:
            let old = try previous()
            if service.status != .enabled { try service.register() }
            if service.status == .requiresApproval {
                return "Разрешите вход SCC в системных настройках. Прежняя запись сохранена."
            }
            guard service.status == .enabled else { throw SystemFailure.unavailable }
            if let old {
                guard old == (try previous()) else { throw SystemFailure.changed }
                try FileManager.default.removeItem(at: legacy)
            }
            return "macOS зарегистрировала приложение. Проверьте запуск при следующем входе."
        case .enabled:
            try service.unregister()
            guard service.status == .notRegistered else { throw SystemFailure.changed }
            return "Запуск при входе выключен."
        case .blocked:
            throw SystemFailure.denied
        }
        #endif
    }
}
