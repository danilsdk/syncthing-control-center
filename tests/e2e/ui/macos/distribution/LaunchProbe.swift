// Launch the installed, uninstrumented bundle on a disposable GitHub-hosted Mac.
import AppKit
import CoreGraphics
import Darwin

@main
@MainActor
private enum LaunchProbe {
    static let identifier = "com.danilsdk.syncthing-control-center"
    enum Failure: Error { case invalid, missing, timeout }

    static var running: [NSRunningApplication] {
        NSRunningApplication.runningApplications(withBundleIdentifier: identifier)
    }

    static func matches(_ app: NSRunningApplication, _ location: URL) -> Bool {
        !app.isTerminated && app.processIdentifier > 0 &&
            app.bundleIdentifier == identifier &&
            app.bundleURL?.resolvingSymlinksInPath().path == location.path &&
            app.executableURL?.resolvingSymlinksInPath().path ==
                location.appendingPathComponent("Contents/MacOS/SCC").path
    }

    // Only public window metadata. No screenshots, accessibility or title access.
    static func visibleWindow(_ pid: pid_t) -> Int? {
        guard let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements],
                                                      kCGNullWindowID) as? [[String: Any]] else { return nil }
        let ids = windows.compactMap { row -> Int? in
            guard (row[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value == pid,
                  (row[kCGWindowLayer as String] as? NSNumber)?.intValue == 0,
                  let bounds = row[kCGWindowBounds as String] as? [String: NSNumber],
                  let width = bounds["Width"], let height = bounds["Height"],
                  width.intValue >= 500, height.intValue >= 400 else { return nil }
            return (row[kCGWindowNumber as String] as? NSNumber)?.intValue
        }
        return ids.count == 1 ? ids.first : nil
    }

    static func probe() async throws {
        let args = CommandLine.arguments
        let env = ProcessInfo.processInfo.environment
        guard args.count == 4, let previous = Int32(args[3]), previous >= 0,
              env["RUNNER_ENVIRONMENT"] == "github-hosted", env["GITHUB_ACTIONS"] == "true",
              env["GITHUB_EVENT_NAME"] == "pull_request",
              env["GITHUB_REPOSITORY"] == "danilsdk/syncthing-control-center" else { throw Failure.invalid }
        let location = URL(fileURLWithPath: args[2], isDirectory: true).resolvingSymlinksInPath()
        let root = URL(fileURLWithPath: args[0]).deletingLastPathComponent().resolvingSymlinksInPath()
        guard root.lastPathComponent.hasPrefix("scc-mac-test-"),
              location.path == root.appendingPathComponent("Applications/SCC.app").path else {
            throw Failure.invalid
        }
        let before = running
        if previous == 0 {
            guard before.isEmpty, args[1] == "open" else { throw Failure.invalid }
        } else {
            guard before.count == 1, matches(before[0], location),
                  before[0].processIdentifier == previous else { throw Failure.missing }
        }
        if args[1] == "quit" {
            guard before[0].terminate() else { throw Failure.invalid }
            for _ in 0..<100 {
                try await Task.sleep(nanoseconds: 100_000_000)
                if running.isEmpty && before[0].isTerminated { print("STOPPED"); return }
            }
        } else if args[1] == "open" {
            let config = NSWorkspace.OpenConfiguration()
            config.activates = true
            config.createsNewApplicationInstance = false
            let app = try await NSWorkspace.shared.openApplication(at: location, configuration: config)
            guard matches(app, location), previous == 0 || app.processIdentifier == previous else {
                throw Failure.invalid
            }
            for _ in 0..<200 {
                try await Task.sleep(nanoseconds: 100_000_000)
                guard matches(app, location) else { throw Failure.missing }
                if app.isFinishedLaunching, app.isActive, running.count == 1,
                   let window = visibleWindow(app.processIdentifier) {
                    print("WINDOW \(app.processIdentifier) \(window)")
                    return
                }
            }
        }
        throw Failure.timeout
    }

    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        Task { @MainActor in
            do {
                try await probe()
                exit(0)
            } catch {
                exit(1)
            }
        }
        app.run()
    }
}
