import Foundation
import UserNotifications

enum FollowUp {
    static func identifier(_ id: String) throws -> String {
        "marketplace.follow-up." + (try RAMService.path(id))
    }

    static func request(_ id: String, at date: Date, now: Date = .now) throws -> UNNotificationRequest {
        let components = Calendar.current.dateComponents([.year, .month, .day, .hour, .minute, .second], from: date)
        guard date.timeIntervalSince(now) >= 60 else { throw RAMError.invalid }
        let content = UNMutableNotificationContent()
        content.title = "Marketplace follow-up"
        content.body = "Open RAM Scout to check your messages."
        content.sound = .default
        return try UNNotificationRequest(identifier: identifier(id), content: content,
            trigger: UNCalendarNotificationTrigger(dateMatching: components, repeats: false))
    }

    static func cancel(_ id: String) {
        guard let key = try? identifier(id) else { return }
        let center = UNUserNotificationCenter.current()
        center.removePendingNotificationRequests(withIdentifiers: [key])
        center.removeDeliveredNotifications(withIdentifiers: [key])
    }
}

#if os(iOS)
import SwiftUI

struct FollowUpControl: View {
    let id: String
    @Environment(\.scenePhase) private var phase
    @State private var date = Date.now.addingTimeInterval(3600)
    @State private var due: Date?
    @State private var issue: String?
    @State private var busy = false

    var body: some View {
        DisclosureGroup {
            VStack(alignment: .leading, spacing: 12) {
                DatePicker("Follow up", selection: $date, in: Date.now..., displayedComponents: [.date, .hourAndMinute])
                    .labelsHidden().accessibilityLabel("Follow up")
                Text("One reminder on this device. Seller names, messages and prices stay off the alert.")
                    .font(.footnote).foregroundStyle(.secondary)
                Button(due == nil ? "Set reminder" : "Reschedule") {
                    busy = true
                    Task { await schedule() }
                }
                if due != nil {
                    Button("Cancel reminder", role: .destructive) {
                        FollowUp.cancel(id)
                        due = nil
                        issue = nil
                    }
                }
                if let issue { Text(issue).font(.footnote).foregroundStyle(.orange) }
            }.padding(.top, 10).disabled(busy)
        } label: {
            Label(due?.formatted(date: .abbreviated, time: .shortened) ?? "Remind me to follow up",
                  systemImage: due == nil ? "bell" : "bell.fill")
                .font(.subheadline.bold())
        }
        .card()
        .task(id: phase) {
            guard phase == .active, !busy, let key = try? FollowUp.identifier(id) else { return }
            let pending = await UNUserNotificationCenter.current().pendingNotificationRequests()
            guard !Task.isCancelled, !busy else { return }
            let trigger = pending.first { $0.identifier == key }?.trigger as? UNCalendarNotificationTrigger
            due = trigger?.nextTriggerDate()
            if let due { date = due }
        }
    }

    @MainActor private func schedule() async {
        defer { busy = false }
        let center = UNUserNotificationCenter.current()
        do {
            guard try await center.requestAuthorization(options: [.alert, .sound]) else {
                issue = "Allow notifications for A1 Scout in Settings to use reminders."
                return
            }
            guard date.timeIntervalSinceNow >= 60 else {
                issue = "Choose a time at least one minute from now."
                return
            }
            try await center.add(FollowUp.request(id, at: date))
            due = date
            issue = nil
        } catch {
            issue = "Couldn’t set the reminder. Check notification settings and try again."
        }
    }
}
#endif
