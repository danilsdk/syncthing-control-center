import Foundation
import UserNotifications

/// Only public request identifiers leave the core response. Neither names nor
/// the single-use consent choice belong in a notification or its userInfo.
enum DeviceRequest: Equatable {
    case folder(UUID)
    case file(String)

    static func pending(_ data: Data) throws -> DeviceRequest? {
        struct Offer: Decodable {
            struct Direct: Decodable { let phase, id: String }
            let phase: String
            let expires: Int?
            let operation: UUID?
            let direct: Direct?
        }
        let offer = try JSONDecoder().decode(Offer.self, from: data)
        if let file = offer.direct, file.phase == "requested" {
            guard file.id.utf8.count == 32, file.id.utf8.allSatisfy({
                (48...57).contains($0) || (97...102).contains($0)
            }) else { return nil }
            return .file(file.id)
        }
        guard offer.phase == "offered", let ttl = offer.expires, ttl > 0,
              let id = offer.operation else { return nil }
        return .folder(id)
    }

    var key: String {
        switch self {
        case .folder(let id): return "folder:" + id.uuidString.lowercased()
        case .file(let id): return "file:" + id
        }
    }
}

// Hiding a window or losing a single poll must not repeat a delivered request.
// The core has at most one pending request of each kind.
struct RequestHistory {
    private var file: DeviceRequest?
    private var folder: DeviceRequest?

    func contains(_ request: DeviceRequest) -> Bool {
        file == request || folder == request
    }

    mutating func record(_ request: DeviceRequest) {
        switch request {
        case .folder: folder = request
        case .file: file = request
        }
    }
}

/// Scheduler notifications stay with the core.
@MainActor
final class RequestNotice: NSObject, UNUserNotificationCenterDelegate {
    private let center = UNUserNotificationCenter.current()
    private let activate: (DeviceRequest) -> Void
    private var operation: DeviceRequest?
    private var history = RequestHistory()
    private var identifier: String?
    private var pending = false

    enum Delivery { case none, pending, accepted, delivered, unavailable }
    private(set) var delivery: Delivery = .none

    init(activate: @escaping (DeviceRequest) -> Void) {
        self.activate = activate
        super.init()
        center.delegate = self
    }

    func requestPermission() async throws -> Bool {
        let granted = try await center.requestAuthorization(options: [.alert])
        clear()
        return granted
    }

    func clear() {
        if let identifier {
            center.removePendingNotificationRequests(withIdentifiers: [identifier])
            center.removeDeliveredNotifications(withIdentifiers: [identifier])
        }
        operation = nil
        identifier = nil
        delivery = .none
    }

    func publish(_ active: DeviceRequest?) async {
        guard !pending else { return }
        guard let active else { clear(); return }
        if active == operation {
            if delivery == .accepted, let id = identifier {
                let delivered = await center.deliveredNotifications()
                if id == identifier, delivered.contains(where: { $0.request.identifier == id }) {
                    delivery = .delivered
                }
            }
            return
        }
        clear()
        guard !history.contains(active) else { return }
        pending = true
        defer { pending = false }
        let id = "scc-offer-" + UUID().uuidString
        operation = active
        identifier = id
        delivery = .pending
        let settings = await center.notificationSettings()
        guard id == identifier else { return }
        guard settings.authorizationStatus == .authorized, settings.alertSetting == .enabled else {
            delivery = .unavailable
            return
        }
        history.record(active)
        let text = UNMutableNotificationContent()
        text.title = "Syncthing Control Center"
        text.body = "Новый запрос ждёт вашего решения в SCC."
        do {
            try await center.add(UNNotificationRequest(identifier: id, content: text, trigger: nil))
            if id == identifier {
                delivery = .accepted
            } else {
                center.removePendingNotificationRequests(withIdentifiers: [id])
                center.removeDeliveredNotifications(withIdentifiers: [id])
            }
        } catch {
            if id == identifier { delivery = .unavailable }
        }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
                                           didReceive response: UNNotificationResponse,
                                           withCompletionHandler completionHandler: @escaping () -> Void) {
        let id = response.notification.request.identifier
        let selected = response.actionIdentifier == UNNotificationDefaultActionIdentifier
        Task { @MainActor in
            defer { completionHandler() }
            if selected, self.identifier == id, let operation = self.operation {
                self.activate(operation)
            }
        }
    }
}
