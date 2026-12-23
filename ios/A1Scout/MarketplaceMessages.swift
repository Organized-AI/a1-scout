import LocalAuthentication
import SwiftUI
import WebKit

// Only the isolated WebKit profile identifier goes in preferences.
@MainActor @Observable final class MarketplaceSession {
    private static let key = "marketplace.webProfile"
    private var profile = UserDefaults.standard.string(forKey: key).flatMap(UUID.init(uuidString:))
    private(set) var data = WKWebsiteDataStore.nonPersistent()
    private(set) var busy = false
    private(set) var generation = UUID()
    var issue: String?
    var saved: Bool { profile != nil }
    var needsUnlock: Bool { saved && !data.isPersistent }

    func prepare(remember: Bool = false) async -> Bool {
        guard !busy else { return false }
        issue = nil
        guard remember || needsUnlock else { return true }
        let attempt = generation
        busy = true
        defer { busy = false }
        do {
            let context = LAContext()
            guard try await context.evaluatePolicy(.deviceOwnerAuthentication,
                localizedReason: "Use your saved Facebook session in A1 Scout."), attempt == generation else { return false }
            let id = profile ?? UUID()
            data = WKWebsiteDataStore(forIdentifier: id)
            profile = id
            UserDefaults.standard.set(id.uuidString, forKey: Self.key)
            return true
        } catch {
            if generation == attempt { issue = "Facebook stays locked. Unlock with your device passcode or biometrics to continue." }
            return false
        }
    }

    func lock() {
        generation = UUID()
        data = .nonPersistent()
        issue = nil
    }

    func end() {
        let old = profile.map { WKWebsiteDataStore(forIdentifier: $0) }
        UserDefaults.standard.removeObject(forKey: Self.key)
        profile = nil
        lock()
        if let old {
            Task { await old.removeData(ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(), modifiedSince: .distantPast) }
        }
    }
}

struct MarketplaceMessages: View {
    @Environment(MarketplaceSession.self) private var session
    let start: (ListingSeed?) -> Void
    @State private var confirm = false

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Label("Facebook Marketplace", systemImage: "bubble.left.and.bubble.right.fill")
                .font(.title3.bold())
            Text("Choose Buying in your inbox for seller replies. To start a new chat, open a listing and choose Message seller.")
                .font(.callout).foregroundStyle(.secondary)
            MarketplaceButton("Open buying inbox", url: MarketLink.inbox, primary: true) { start(ListingSeed(link: $0)) }
            MarketplaceButton("Browse listings", url: MarketLink.browse) { start(ListingSeed(link: $0)) }
            Text("You send messages directly on Facebook here. Scout only saves replies you choose to log.")
                .font(.footnote).foregroundStyle(.secondary)
        }.card()
        VStack(alignment: .leading, spacing: 12) {
            Label(session.saved ? "Saved on this device" : "Temporary session",
                  systemImage: session.needsUnlock ? "lock.fill" : "lock.shield")
                .font(.headline)
            if session.saved {
                Text("After Scout locks, use your device passcode or biometrics to reopen Facebook. Facebook may still ask you to sign in.")
                    .font(.footnote).foregroundStyle(.secondary)
                if !session.needsUnlock { Button("Lock Facebook") { session.lock() } }
            } else {
                Text("Sign-in expires when Scout locks. Choose to remember Facebook before signing in to keep the session on this device.")
                    .font(.footnote).foregroundStyle(.secondary)
                Button("Remember Facebook on this device") {
                    Task { _ = await session.prepare(remember: true) }
                }
            }
            Button(session.saved ? "Forget Facebook on this device" : "End temporary session", role: .destructive) {
                confirm = true
            }
            .confirmationDialog("Clear this Facebook session from Scout?", isPresented: $confirm, titleVisibility: .visible) {
                Button("Clear session", role: .destructive) { session.end() }
            }
            if let issue = session.issue { Text(issue).font(.footnote).foregroundStyle(.orange) }
        }.card().disabled(session.busy)
    }
}
