import Foundation

enum MarketLink {
    static let inbox = URL(string: "https://www.facebook.com/marketplace/inbox/")!
    static let browse = URL(string: "https://www.facebook.com/marketplace/")!
    static let messages = URL(string: "https://www.facebook.com/messages/")!

    static func allowsWebPage(_ url: URL?) -> Bool {
        guard let url, url.scheme == "https", url.user == nil, url.password == nil,
              url.port == nil || url.port == 443, let host = url.host?.lowercased() else { return false }
        return ["facebook.com", "www.facebook.com", "m.facebook.com", "web.facebook.com"].contains(host)
    }

    static func webDestination(_ url: URL?) -> URL? {
        if allowsWebPage(url) { return url }
        guard let url, let thread = conversation(url.absoluteString) else { return nil }
        return messages.appending(path: "t").appending(path: thread.lastPathComponent, directoryHint: .isDirectory)
    }

    private static func match(_ raw: String, pattern: String) -> String? {
        let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let regex = try? NSRegularExpression(pattern: pattern, options: .caseInsensitive),
              let result = regex.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)),
              let range = Range(result.range(at: 1), in: text) else { return nil }
        return String(text[range])
    }

    static func listing(_ raw: String) -> URL? {
        guard let id = match(raw, pattern: #"^https://(?:(?:www|m)\.)?facebook\.com/marketplace/item/([0-9]{5,25})/?(?:[?#].*)?$"#) else { return nil }
        return URL(string: "https://www.facebook.com/marketplace/item/\(id)/")
    }
    static func conversation(_ raw: String) -> URL? {
        guard let id = match(raw, pattern: #"^https://(?:www\.)?(?:messenger\.com/t|facebook\.com/messages/t)/([0-9]{5,25})/?(?:[?#].*)?$"#) else { return nil }
        return URL(string: "https://www.messenger.com/t/\(id)/")
    }
}

struct MarketFeed: Decodable, Sendable {
    struct Ranking: Decodable, Sendable { var ranked: [Deal] }
    struct Pull: Decodable, Sendable {
        struct Source: Decodable, Sendable { var status: String?; var observedAt: String? }
        var sources: [String: Source]?
        var stale: Bool?
    }
    struct Meta: Decodable, Sendable {
        struct Spend: Decodable, Sendable {
            let budget: Double?
            let cap: Double?
            let used: Double?
            var limit: Double? { [budget, cap].compactMap { $0 }.min() }
        }
        var apify: Spend?
    }
    let generatedAt: String?
    let deals: Ranking
    let pull: Pull?
    let meta: Meta?
    var facebook: Pull.Source? { pull?.sources?["fbm"] }
    var overBudget: Bool {
        guard let used = meta?.apify?.used, let limit = meta?.apify?.limit else { return false }
        return used >= limit
    }
    func stale(at now: Date) -> Bool { pull?.stale == true || !recent(generatedAt, at: now, seconds: 86400) }
}

struct Deal: Decodable, Sendable {
    struct Reference: Decodable, Sendable {
        let groupKey: String?
        let median: Double?
        let low: Double?
        let high: Double?
        let offers: Int?
        let match: String?
    }
    let title: String
    let source: String
    let url: String?
    let price: Double?
    let family: String?
    let chip: String?
    let variant: String?
    let memoryGb: Int?
    let storageGb: Int?
    let market: Reference?
    let vsMarket: Double?
    let status: String?
    let sourceStale: Bool?
    let observedAt: String?
    let statusCheckedAt: String?
    let flags: [String]?
    var isFacebook: Bool { source == "fbm" }
    var available: Bool { !["pending", "sold", "removed", "ended", "unavailable"].contains(status ?? "") }
    var link: URL? {
        if isFacebook { return MarketLink.listing(url ?? "") }
        guard let url, let target = URL(string: url), target.scheme == "https", target.host != nil,
              target.user == nil, target.password == nil else { return nil }
        return target
    }
    var specs: String {
        [chip, variant == "Base" ? nil : variant, memoryGb.map { "\($0) GB RAM" },
         storageGb.map { "\($0) GB SSD" }].compactMap { $0 }.joined(separator: " · ")
    }
}

struct MarketHistory: Decodable, Sendable {
    struct Point: Decodable, Sendable {
        let family: String?
        let chip: String?
        let variant: String?
        let memoryGb: Int?
        let cpu: String?
        let gpu: String?
        let offers: Int?
        let low: Double?
        let high: Double?
        let observedDay: String
        let groupKey: String
        let median: Double?
        var day: Date? { date(observedDay + "T00:00:00Z") }
    }
    let daysOfData: [Point]
    var latest: [Point] {
        Dictionary(grouping: daysOfData.filter { $0.day != nil && ($0.median ?? 0) > 0 }, by: \.groupKey)
            .values.compactMap { $0.max { $0.observedDay < $1.observedDay } }
            .sorted { ($0.median ?? 0, $0.groupKey) < ($1.median ?? 0, $1.groupKey) }
    }
    func series(for key: String) -> [Point] {
        daysOfData.filter { $0.groupKey == key && $0.day != nil && ($0.median ?? 0) > 0 }
            .sorted { $0.observedDay < $1.observedDay }
    }
}

struct Limits: Codable, Sendable {
    let opening: Int
    let counter1: Int
    let final: Int
    let walkAway: Int
    var valid: Bool { opening > 0 && opening <= counter1 && counter1 <= final && final <= walkAway && walkAway < 1_000_000 }
}

struct ListingInput: Encodable, Sendable {
    let url: String
    let title: String
    let asking: Int
    let ladder: Limits
    init?(_ link: String, title: String, asking: Int, ladder: Limits) {
        guard let target = MarketLink.listing(link), (1..<1_000_000).contains(asking),
              ladder.valid, ladder.opening <= asking else { return nil }
        self.url = target.absoluteString
        self.title = String(title.trimmingCharacters(in: .whitespacesAndNewlines).prefix(200))
        self.asking = asking
        self.ladder = ladder
    }
}

struct Negotiation: Decodable, Identifiable, Sendable {
    struct Line: Decodable, Sendable {
        let side: String
        let status: String
        let text: String?
        let amount: Double?
        let at: String?
        let messageId: String?
        let kind: String?
    }
    struct Checks: Decodable, Sendable {
        struct Check: Decodable, Sendable { let label: String; let ok: Bool }
        let acceptOpen: Bool
        let items: [Check]
    }
    let negotiationId: String
    let title: String?
    let url: String?
    let mode: String
    let status: String
    let ask: Double?
    let offer: Double?
    let ladder: Limits?
    let thread: [Line]
    let checklist: Checks?
    var id: String { negotiationId }
    var listing: URL? { MarketLink.listing(url ?? "") }
    var closed: Bool { ["agreed", "bought", "walked", "lost", "expired"].contains(status) }
    var name: String { title?.isEmpty == false ? title! : "Marketplace listing" }
    func canCopy(_ text: String, kind: String?) -> Bool {
        permits(kind) && !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && text.utf16.count <= 2000
    }
    func permits(_ kind: String?) -> Bool {
        !closed && mode == "message" && (kind != "accept" || checklist?.acceptOpen == true)
    }
}

struct Negotiations: Decodable, Sendable { let negotiations: [Negotiation] }
struct Suggestion: Decodable, Sendable {
    struct Draft: Decodable, Sendable { let text: String; let kind: String; let amount: Double?; let source: String? }
    struct Move: Decodable, Sendable { let reason: String? }
    let move: Move
    let drafts: [Draft]
}
struct Logged: Decodable, Sendable { let negotiation: Negotiation; let suggestion: Suggestion? }
struct MessageInput: Encodable, Sendable {
    var direction: String?
    var body: String?
    var amount: Int?
    var status: String?
    var kind: String?
    var messageId: String?
}
