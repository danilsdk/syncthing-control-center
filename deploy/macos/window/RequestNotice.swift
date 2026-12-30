import Foundation
import UserNotifications

/// Only handles fresh device invitations. Scheduler notifications stay with the core.
@MainActor
final class RequestNotice: NSObject, UNUserNotificationCenterDelegate {
    private let center = UNUserNotificationCenter.current()
    private let activate: (UUID) -> Void
    private var operation: UUID?
    private var identifier: String?
    private var pending = false

    enum Delivery { case none, pending, accepted, delivered, unavailable }
    private(set) var delivery: Delivery = .none

    init(activate: @escaping (UUID) -> Void) {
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

    func publish(_ active: UUID?) async {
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
