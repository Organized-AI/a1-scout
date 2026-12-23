import Foundation
import Observation

@MainActor @Observable final class Monitor {
    private var service: Service?
    private var generation = UUID()
    private var clockOffset: TimeInterval = 0
    private var detailsAt: Date?
    private(set) var activity = Activity()
    private(set) var updated: Date?
    private(set) var demo: Drive?
    private(set) var loading = false
    private(set) var sending = false
    private(set) var expired = false
    private(set) var picks: [Pick]?
    private(set) var scores: [Score]?
    private(set) var count: Int?
    var problem: String?
    var detailsProblem = false
    var connected: Bool { service != nil || demo != nil }
    var now: Date { Date().addingTimeInterval(clockOffset) }
    var drive: Drive { demo ?? activity.drive(now) }
    var pending: Bool { sending || activity.pending(now) }
    var canSend: Bool {
        !pending && !loading && !expired && problem == nil &&
        (demo != nil || (updated?.timeIntervalSinceNow ?? -100) > -60)
    }
    var interval: Int { pending || drive == .busy || drive == .interrupted ? 8 : 30 }

    func restore() async {
        guard !connected else { return }
        do { if let token = try Vault.read() { await connect(token, save: false) } }
        catch { problem = ScoutError.keychain.errorDescription }
    }

    func connect(_ token: String, save: Bool = true) async {
        guard !loading, !connected, !token.isEmpty else { return }
        loading = true
        problem = nil
        defer { loading = false }
        let api = Service(token: token)
        do {
            let first = try await api.activity()
            if save { try Vault.save(token) }
            service = api
            accept(first)
        } catch { problem = message(error) }
    }

    private func accept(_ response: Activity) {
        activity = response
        updated = Date()
        clockOffset = date(response.serverTime)?.timeIntervalSinceNow ?? 0
        problem = nil
    }

    private func message(_ error: Error) -> String {
        (error as? ScoutError)?.errorDescription ?? ScoutError.unavailable.errorDescription!
    }

    func refresh(full: Bool = true) async {
        guard let service, !loading, !sending, !expired else { return }
        let session = generation
        loading = true
        defer { if session == generation { loading = false } }
        do {
            let value = try await service.activity()
            guard session == generation else { return }
            accept(value)
            if full || (detailsAt?.timeIntervalSinceNow ?? -500) < -120 {
                async let state = try? service.state()
                async let list = try? service.picks()
                async let board = try? service.scores()
                let (s, p, b) = await (state, list, board)
                guard session == generation, !Task.isCancelled else { return }
                if let p { picks = p }
                if let b { scores = Score.ranked(b.rows) }
                count = s?.counts["new"] ?? p?.count ?? count
                detailsProblem = s == nil || p == nil || b == nil
                detailsAt = Date()
            }
        } catch {
            guard session == generation, !Task.isCancelled else { return }
            problem = message(error)
            if case ScoutError.rejected = error { expired = true }
        }
    }

    func perform(_ action: Command) async {
        guard canSend, drive.commands.contains(action) else { return }
        if demo != nil {
            preview(action == .run ? .busy : action == .eject ? .ejected : .idle)
            return
        }
        guard let service else { return }
        sending = true
        defer { sending = false }
        do {
            let current = try await service.activity()
            let sameMac = current.presence?.machine == activity.presence?.machine
            accept(current)
            guard sameMac, drive.commands.contains(action), !activity.pending(now) else { throw ScoutError.changed }
            let ticket = try await service.send(action)
            if action == .run { activity.runRequest = ticket } else { activity.driveRequest = ticket }
        } catch { problem = message(error) }
    }

    func disconnect() {
        guard !sending else { return }
        if demo == nil {
            do { try Vault.forget() }
            catch { problem = message(error); return }
        }
        generation = UUID()
        service = nil
        loading = false
        expired = false
        problem = nil
        detailsProblem = false
        detailsAt = nil
        demo = nil
        activity = Activity()
        updated = nil
        picks = nil
        scores = nil
        count = nil
    }

    func preview(_ mode: Drive) {
        guard service == nil, !loading else { return }
        demo = mode
        let time = Date()
        let busy = mode == .busy || mode == .interrupted
        let mounted = mode == .busy || mode == .idle
        let queue = [Item(repo: "mlx-community/Qwen3-8B", bytes: 5.2e9, when: "next plug-in"),
                     Item(repo: "openai/whisper-large-v3", bytes: 3.1e9, when: "next plug-in"),
                     Item(repo: "google/gemma-3-4b-it", bytes: 8e9, when: "needs license")]
        let run = Run(state: "running", phase: "Downloading", updatedAt: time.ISO8601Format(),
                      dlStartedAt: time.addingTimeInterval(-105).ISO8601Format(),
                      current: Item(repo: "mlx-community/Qwen3-14B", totalBytes: 9e9, doneBytes: 5.8e9),
                      done: [Item(repo: "openai/whisper-small", bytes: 2.4e9)],
                      queue: [Item(repo: "BAAI/bge-small-en", bytes: 1.4e9, when: "now")])
        let presence = Presence(at: mode == .offline ? nil : time.ISO8601Format(), present: mounted,
                                attached: mounted || mode == .ejected, busy: busy, freeBytes: 736e9)
        accept(Activity(presence: presence, activity: busy ? run : nil,
                        machines: [Machine(label: "Mac Studio", fresh: mode != .offline, present: mounted,
                                           attached: presence.attached == true, active: true)], next: queue))
        picks = [Pick(repo: "mlx-community/Qwen3-8B", kind: "model", summary: "A compact language model for local inference.", sizeBytes: 5.2e9, license: "Apache 2.0"),
                 Pick(repo: "openai/whisper-large-v3", kind: "model", summary: "Speech recognition and translation.", sizeBytes: 3.1e9)]
        count = picks?.count
        scores = [Score(suite: "sql-ga4", model: "Qwen3-14B", score: 0.94, tokS: 51),
                  Score(suite: "gtm-debug", model: "Qwen3-8B", score: 0.89, tokS: 74),
                  Score(suite: "sql-ga4", model: "Qwen3-8B", score: 0.81, tokS: 78)]
    }
}
