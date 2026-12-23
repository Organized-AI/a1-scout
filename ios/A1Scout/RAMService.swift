import Foundation
import Observation

enum RAMError: String, Error {
    case denied = "Use the RAM Scout owner key or sync passphrase. The A1 token won’t work here."
    case conflict = "This negotiation has changed or a device check is pending. Refresh before continuing."
    case invalid = "Check the Marketplace link, prices and message length."
    case limited = "Too many attempts. Wait before trying again."
    case unavailable = "RAM Scout is unavailable. Refresh to check the latest state before retrying."
    case unexpected = "RAM Scout returned an unexpected response. Refresh to check your changes."
}

struct RAMService: Sendable {
    private static let base = URL(string: "https://scout.organizedai.vip/RAM/api/")!
    private static let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.timeoutIntervalForRequest = 20
        return URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
    }()

    static func encode<T: Encodable>(_ value: T) throws -> Data {
        let encoder = JSONEncoder()
        encoder.keyEncodingStrategy = .convertToSnakeCase
        return try encoder.encode(value)
    }

    static func decode<T: Decodable>(_ data: Data) throws -> T {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(T.self, from: data)
    }

    private static func read<T: Decodable & Sendable>(_ request: URLRequest) async throws -> T {
        let (data, response) = try await session.data(for: request)
        switch (response as? HTTPURLResponse)?.statusCode {
        case 200, 201: break
        case 401, 403: throw RAMError.denied
        case 409: throw RAMError.conflict
        case 400, 413, 422: throw RAMError.invalid
        case 429: throw RAMError.limited
        default: throw RAMError.unavailable
        }
        do { return try decode(data) } catch { throw RAMError.unexpected }
    }

    static func market() async throws -> MarketFeed {
        try await read(URLRequest(url: base.appending(path: "deals")))
    }

    static func history(chip: String) async throws -> MarketHistory {
        let url = base.appending(path: "history/market").appending(queryItems: [
            URLQueryItem(name: "chip", value: chip), URLQueryItem(name: "days", value: "30")
        ])
        return try await read(URLRequest(url: url))
    }

    static func path(_ id: String) throws -> String {
        guard id.range(of: #"^neg_[0-9a-f]{24}$"#, options: .regularExpression) != nil, id.count == 28
        else { throw RAMError.invalid }
        return id
    }

    let key: String
    private func owner<T: Decodable & Sendable>(_ suffix: String = "", body: Data? = nil) async throws -> T {
        guard !key.isEmpty, !key.contains("\n"), !key.contains("\r") else { throw RAMError.denied }
        var url = Self.base.appending(path: "negotiations")
        if !suffix.isEmpty { url.append(path: suffix) }
        var request = URLRequest(url: url)
        request.setValue("Bearer " + key, forHTTPHeaderField: "Authorization")
        if let body {
            request.httpMethod = "POST"
            request.httpBody = body
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return try await Self.read(request)
    }
    func board() async throws -> Negotiations { try await owner() }
    func start(_ input: ListingInput) async throws -> Negotiation { try await owner(body: Self.encode(input)) }
    func suggest(_ id: String) async throws -> Suggestion {
        try await owner(Self.path(id) + "/suggest", body: Data("{}".utf8))
    }
    func record(_ id: String, input: MessageInput) async throws -> Logged {
        try await owner(Self.path(id) + "/messages", body: Self.encode(input))
    }
}

@MainActor @Observable final class RAMStore {
    var feed: MarketFeed?
    var loading = false
    var marketError: String?
    private var service: RAMService?
    private var generation = UUID()
    private(set) var threads: [Negotiation] = []
    private(set) var working = false
    var issue: String?
    var unlocked: Bool { service != nil }

    func refresh() async {
        guard !loading else { return }
        loading = true
        defer { loading = false }
        do {
            feed = try await RAMService.market()
            marketError = nil
        } catch { if !Task.isCancelled { marketError = "Couldn’t update prices. Pull down to retry." } }
    }

    func lock() {
        generation = UUID()
        service = nil
        threads = []
        working = false
        issue = nil
    }

    private func attempt<T: Sendable>(_ operation: () async throws -> T) async -> T? {
        guard !working else { return nil }
        let current = generation
        working = true
        issue = nil
        defer { if generation == current { working = false } }
        do {
            let result = try await operation()
            return current == generation ? result : nil
        } catch {
            guard current == generation, !Task.isCancelled else { return nil }
            if case RAMError.denied = error { lock() }
            issue = ((error as? RAMError) ?? .unavailable).rawValue
            return nil
        }
    }

    func unlock(_ key: String? = nil) async {
        let api = key.map { RAMService(key: $0) } ?? service
        guard let api, let board = await attempt({ try await api.board() }) else { return }
        service = api
        threads = board.negotiations.filter { $0.mode == "message" && $0.listing != nil }
        for thread in threads where thread.closed { FollowUp.cancel(thread.id) }
    }
    private func update(_ thread: Negotiation) {
        threads.removeAll { $0.id == thread.id }
        threads.insert(thread, at: 0)
    }
    func start(_ input: ListingInput) async -> String? {
        guard let service, let thread = await attempt({ try await service.start(input) }) else { return nil }
        update(thread)
        return thread.id
    }
    func suggest(_ id: String) async -> Suggestion? {
        guard let service else { return nil }
        return await attempt { try await service.suggest(id) }
    }
    func record(_ id: String, input: MessageInput) async -> Logged? {
        guard let service, let result = await attempt({ try await service.record(id, input: input) }) else { return nil }
        if input.direction == "in" || result.negotiation.closed { FollowUp.cancel(id) }
        update(result.negotiation)
        return result
    }
}
