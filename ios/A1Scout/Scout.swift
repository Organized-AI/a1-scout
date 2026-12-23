import Foundation

func date(_ string: String?) -> Date? {
    guard let string else { return nil }
    return (try? Date(string, strategy: .iso8601)) ??
        (try? Date(string, strategy: .iso8601.time(includingFractionalSeconds: true)))
}

func recent(_ stamp: String?, at now: Date, seconds: Double) -> Bool {
    guard let time = date(stamp) else { return false }
    return (-10..<seconds).contains(now.timeIntervalSince(time))
}

struct Item: Decodable, Sendable {
    var kind: String?
    let repo: String
    var bytes: Double?
    var when: String?
    var totalBytes: Double?
    var doneBytes: Double?
    var startedAt: String?
    var name: String { repo.components(separatedBy: "/").last ?? repo }
    var fraction: Double { (totalBytes ?? 0) > 0 ? min(1, max(0, (doneBytes ?? 0) / (totalBytes ?? 1))) : 0 }
}

struct Run: Decodable, Sendable {
    struct Block: Decodable, Sendable { let hint: String? }
    var state: String?
    var phase: String?
    var updatedAt: String?
    var dlStartedAt: String?
    var finishedAt: String?
    var finished: Bool?
    var summary: String?
    var current: Item?
    var done: [Item]?
    var queue: [Item]?
    var blocked: Block?
    var waiting: [Item] { (queue ?? []).filter { $0.when == "now" } }
    var complete: [Item] { done ?? [] }
    var previous: Double { complete.reduce(0) { $0 + max(0, $1.bytes ?? 0) } }
    var downloaded: Double { previous + (current?.fraction ?? 0) * max(0, current?.totalBytes ?? 0) }
    var total: Double { previous + max(0, current?.totalBytes ?? 0) + waiting.reduce(0) { $0 + max(0, $1.bytes ?? 0) } }
    var fraction: Double { total > 0 ? min(1, downloaded / total) : 0 }
    func speed(asOf: Date?) -> Double? {
        guard let asOf, let start = date(dlStartedAt ?? current?.startedAt),
              asOf.timeIntervalSince(start) > 20, downloaded > 0 else { return nil }
        return downloaded / asOf.timeIntervalSince(start)
    }
}

struct Presence: Decodable, Sendable {
    var machine: String?
    var at: String?
    var present: Bool?
    var attached: Bool?
    var busy: Bool?
    var freeBytes: Double?
    var logrun: Run?
}

struct Machine: Decodable, Sendable {
    let label: String
    var fresh: Bool
    var present: Bool
    var attached: Bool
    var active: Bool
}

enum Command: String, Identifiable, Sendable {
    case run, eject, mount
    var id: String { rawValue }
    var title: String {
        switch self { case .run: "Run now"; case .eject: "Eject A1"; case .mount: "Mount A1" }
    }
    var detail: String {
        switch self {
        case .run: "Your Mac will start the next download run on the A1."
        case .eject: "Your Mac will eject the A1. Wait for confirmation before disconnecting it."
        case .mount: "Your Mac will mount the connected A1 drive."
        }
    }
}

enum Drive: String, CaseIterable, Sendable {
    case busy = "Run in progress", idle = "Mounted", ejected = "Ejected"
    case interrupted = "Drive disconnected", absent = "Unplugged", offline = "Mac offline"

    var commands: [Command] {
        switch self { case .idle: [.run, .eject]; case .ejected: [.mount]; default: [] }
    }
    var message: String {
        switch self {
        case .busy: "Keep the A1 connected to your Mac."
        case .idle: "Ready for a run or safe to eject."
        case .ejected: "Safe to unplug or mount again."
        case .interrupted: "Reconnect the A1 to resume unfinished items."
        case .absent: "Your Mac is online. Connect the A1 to get started."
        case .offline: "Waiting for a heartbeat from your Mac."
        }
    }
}

struct Ticket: Decodable, Sendable {
    var state: String
    var at: String?
    var ackedAt: String?
    var action: String?
}

struct Activity: Decodable, Sendable {
    struct License: Decodable, Sendable { var access: String? }
    var presence: Presence?
    var activity: Run?
    var machines: [Machine]?
    var next: [Item]?
    var licenses: [String: License]?
    var runRequest: Ticket?
    var driveRequest: Ticket?
    var serverTime: String?

    func live(_ now: Date) -> Bool {
        activity?.state == "running" && recent(activity?.updatedAt, at: now, seconds: 90)
    }
    func drive(_ now: Date) -> Drive {
        let fresh = recent(presence?.at, at: now, seconds: 240)
        let mounted = fresh && presence?.present == true
        if live(now) || (mounted && presence?.busy == true) { return mounted ? .busy : .interrupted }
        if mounted { return .idle }
        if !fresh { return .offline }
        return presence?.attached == true ? .ejected : .absent
    }
    func run(_ now: Date) -> Run? {
        if live(now) { return activity }
        guard drive(now) == .busy, presence?.logrun?.finished != true else { return nil }
        return presence?.logrun
    }
    func pending(_ now: Date) -> Bool {
        [runRequest, driveRequest].compactMap { $0 }.contains {
            $0.state == "pending" && recent($0.at, at: now, seconds: 600)
        }
    }
    func failure(_ now: Date) -> String? {
        for ticket in [driveRequest, runRequest].compactMap({ $0 }) where recent(ticket.ackedAt ?? ticket.at, at: now, seconds: 600) {
            switch ticket.state {
            case "busy": return "The Mac was busy. Try again when the current run finishes."
            case "absent": return "The Mac couldn’t find the drive. Check the connection."
            case "failed": return "The Mac couldn’t complete your request."
            default: continue
            }
        }
        return nil
    }
    var blocked: [String] {
        let denied = (licenses ?? [:]).filter { $0.value.access == "blocked" }.keys
        return Set(denied).union((next ?? []).filter { $0.when == "needs license" }.map(\.repo)).sorted()
    }
}

struct Pick: Decodable, Sendable {
    let repo: String
    var kind: String?
    var summary: String?
    var sizeBytes: Double?
    var license: String?
    var url: URL? {
        let parts = repo.components(separatedBy: "/")
        guard parts.count == (kind == "paper" ? 1 : 2),
              parts.allSatisfy({ !$0.isEmpty && $0 != "." && $0 != ".." &&
                  $0.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || "._-".contains($0)) } }) else { return nil }
        if kind == "code" { return URL(string: "https://github.com/" + repo) }
        let paths = ["model": "", "dataset": "datasets/", "space": "spaces/", "paper": "papers/", "collection": "collections/"]
        guard let prefix = paths[kind ?? "model"] else { return nil }
        return URL(string: "https://huggingface.co/" + prefix + repo)
    }
}

struct Score: Decodable, Sendable {
    let suite: String
    let model: String
    var score: Double?
    var tokS: Double?
    var error: String?
    var machine: String?
    static func ranked(_ rows: [Score]) -> [Score] {
        rows.filter { ($0.error ?? "").isEmpty && $0.score != nil }.sorted {
            ($0.score ?? 0, $0.tokS ?? 0) > ($1.score ?? 0, $1.tokS ?? 0)
        }
    }
}

struct Board: Decodable, Sendable { let rows: [Score] }
struct Counts: Decodable, Sendable { let counts: [String: Int] }
struct Reply: Decodable, Sendable {
    let ok: Bool
    var runRequest: Ticket?
    var driveRequest: Ticket?
}
