import AppKit
import Foundation
import WebKit

enum SystemFailure: Error { case unavailable, denied, changed }

struct SystemState: Decodable, Equatable {
    let v: Int
    let stage, role, notification_owner: String
    let operation: String?

    var center: Bool { role == "center" && stage == "ready" }

    var mutable: Bool {
        guard v == 1, notification_owner == "core", operation == nil else { return false }
        if center || stage == "choose" || stage == "retired" { return true }
        if role == "center" { return ["source", "owner", "failed"].contains(stage) }
        return role == "device" && ["invitation", "paired", "source", "device", "verify", "failed"].contains(stage)
    }

    var label: String {
        if let operation {
            switch operation {
            case "recovering": return "Идёт восстановление"
            case "updating": return "Устанавливается обновление"
            case "transferring": return "Идёт перенос центра"
            case "removing": return "Идёт удаление"
            default: return "Состояние операции неизвестно"
            }
        }
        if center { return "Центр запущен" }
        if stage == "paired", role == "device" { return "Служба устройства запущена" }
        if stage == "failed" { return "Нужно проверить запуск" }
        if stage == "retired" { return "Управление передано" }
        if stage == "unknown" { return "Нет свежего состояния" }
        return mutable ? "Ожидается настройка" : "Идёт запуск"
    }
}

private final class NoRedirect: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

struct SystemPermission: Equatable {
    let state: SystemState
    fileprivate let session: String?
    fileprivate let csrf: String?
}

// Keep the authorization and the fixed local routes outside the web page.
@MainActor
final class SystemAccess {
    private enum Route: String {
        case status = "/_desktop/status"
        case account = "/api/auth/me"
        case maintenance = "/setup/maintenance"
        case stop = "/setup/stop"
        case local = "/setup/state"
        case sharing = "/setup/share/status"
    }

    private let session: URLSession
    private let channel: DesktopChannel
    private let home: URL
    private weak var browser: WKWebView?
    private var valid = true

    init(_ channel: DesktopChannel, _ view: WKWebView, home: URL) {
        self.channel = channel
        self.browser = view
        self.home = home
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.urlCredentialStorage = nil
        config.connectionProxyDictionary = [:]
        config.timeoutIntervalForRequest = 4
        config.timeoutIntervalForResource = 6
        session = URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
    }

    func close() {
        valid = false
        session.invalidateAndCancel()
    }

    private func request(_ route: Route, cookie: String? = nil, token: String? = nil) async throws -> Data {
        guard valid, let url = URL(string: channel.origin + route.rawValue),
              channel.allows(url, navigation: false) else { throw SystemFailure.changed }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData)
        var cookies = "scc_window=" + channel.access
        if let cookie { cookies += "; scc_session=" + cookie }
        request.setValue(cookies, forHTTPHeaderField: "Cookie")
        if route.rawValue.hasPrefix("/setup/") {
            request.setValue("desktop-v1", forHTTPHeaderField: "X-SCC-Setup")
        }
        if route == .stop {
            request.httpMethod = "POST"
            request.setValue(channel.origin, forHTTPHeaderField: "Origin")
            request.setValue(token, forHTTPHeaderField: "X-CSRF-Token")
            request.httpBody = Data()
        }
        let (bytes, reply) = try await session.bytes(for: request)
        guard let response = reply as? HTTPURLResponse, response.url == url,
              response.statusCode == (route == .stop ? 204 : 200) else { throw SystemFailure.denied }
        if route == .account, response.value(forHTTPHeaderField: "X-SCC-Desktop") != "1" {
            throw SystemFailure.denied
        }
        var data = Data()
        for try await byte in bytes {
            guard data.count < 262144 else { throw SystemFailure.unavailable }
            data.append(byte)
        }
        try Task.checkCancellation()
        guard valid else { throw SystemFailure.changed }
        return data
    }

    func status() async throws -> SystemState {
        let stage = try await channel.stage(home: home)
        let data = try await request(.status)
        let state = try JSONDecoder().decode(SystemState.self, from: data)
        guard let object = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              object.keys.contains("operation"), state.v == 1, state.stage == stage,
              state.notification_owner == "core" else { throw SystemFailure.changed }
        return state
    }

    private func account(_ view: WKWebView) async throws -> String {
        let all = await view.configuration.websiteDataStore.httpCookieStore.allCookies()
        let sessions = all.filter { $0.name == "scc_session" }
        guard sessions.count == 1, let cookie = sessions.first, cookie.isHTTPOnly,
              cookie.domain == "127.0.0.1", cookie.path == "/", !cookie.value.isEmpty,
              cookie.value.utf8.count <= 4096,
              cookie.value.utf8.allSatisfy({ (33...126).contains($0) && $0 != 59 }) else {
            throw SystemFailure.denied
        }
        return cookie.value
    }

    func permission(_ state: SystemState) async throws -> SystemPermission {
        guard state.mutable, let view = browser, let page = view.url, !view.isLoading,
              channel.allows(page, navigation: true), try await status() == state else {
            throw SystemFailure.denied
        }
        var cookie: String?
        var token: String?
        if state.center {
            let sessionID = try await account(view)
            let data = try await request(.account, cookie: sessionID)
            guard let reply = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let user = reply["user"] as? [String: Any], let id = user["id"] as? String,
                  UUID(uuidString: id) != nil,
                  user["role"] == nil || user["role"] as? String == "administrator",
                  let csrf = reply["csrf_token"] as? String, !csrf.isEmpty else { throw SystemFailure.denied }
            _ = try await request(.maintenance, cookie: sessionID)
            guard try await account(view) == sessionID else { throw SystemFailure.changed }
            cookie = sessionID
            token = csrf
        }
        guard valid, page == view.url, !view.isLoading, try await status() == state else {
            throw SystemFailure.changed
        }
        return SystemPermission(state: state, session: cookie, csrf: token)
    }

    func stop(_ expected: SystemPermission) async throws {
        guard try await permission(expected.state) == expected else { throw SystemFailure.changed }
        _ = try await request(.stop, cookie: expected.session, token: expected.csrf)
    }

    func invitation() async throws -> UUID? {
        let data = try await request(.local)
        guard let state = try JSONSerialization.jsonObject(with: data) as? [String: Any],
              state["stage"] as? String == "paired", state["link"] as? String == "online",
              let summary = state["device_summary"] as? [String: Any], summary["fresh"] as? Bool == true
        else { return nil }
        let offer = try await request(.sharing)
        guard let item = try JSONSerialization.jsonObject(with: offer) as? [String: Any],
              item["phase"] as? String == "offered", let ttl = item["expires"] as? Int, ttl > 0,
              let id = item["operation"] as? String else { return nil }
        return UUID(uuidString: id)
    }
}
