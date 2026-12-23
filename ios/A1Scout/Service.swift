import Foundation
import Security

enum ScoutError: LocalizedError {
    case rejected, unavailable, changed, keychain, invalid
    var errorDescription: String? {
        switch self {
        case .rejected: "That token was rejected. Check your Scout token."
        case .unavailable: "Couldn’t reach A1 Scout. Check your connection and retry."
        case .changed: "The drive state changed. Refresh before trying again."
        case .keychain: "Unable to access the Keychain. Unlock your device and retry."
        case .invalid: "Unexpected response from A1 Scout."
        }
    }
}

enum Vault {
    private static var key: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: "vip.organizedai.A1Scout",
         kSecAttrAccount as String: "scout"]
    }
    static func read() throws -> String? {
        var query = key
        query[kSecReturnData as String] = true
        var value: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &value)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let data = value as? Data else { throw ScoutError.keychain }
        return String(decoding: data, as: UTF8.self)
    }
    static func save(_ token: String) throws {
        let fields: [String: Any] = [kSecValueData as String: Data(token.utf8),
            kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly]
        let status = SecItemUpdate(key as CFDictionary, fields as CFDictionary)
        if status == errSecSuccess { return }
        guard status == errSecItemNotFound,
              SecItemAdd(key.merging(fields) { _, new in new } as CFDictionary, nil) == errSecSuccess
        else { throw ScoutError.keychain }
    }
    static func forget() throws {
        let status = SecItemDelete(key as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else { throw ScoutError.keychain }
    }
}

private final class NoRedirect: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

struct Service: Sendable {
    let token: String
    private static let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.timeoutIntervalForRequest = 15
        return URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
    }()

    static func request(path: String, command: Command? = nil) -> URLRequest {
        var request = URLRequest(url: URL(string: "https://a1-scout.jordan-691.workers.dev/api/" + path)!)
        if let command {
            request.httpMethod = "POST"
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = Data((command == .run ? "{}" : #"{"action":"\#(command.rawValue)"}"#).utf8)
        }
        return request
    }

    private func fetch<T: Decodable & Sendable>(_ path: String, command: Command? = nil) async throws -> T {
        var request = Self.request(path: path, command: command)
        request.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
        let (data, response) = try await Self.session.data(for: request)
        switch (response as? HTTPURLResponse)?.statusCode {
        case 200: break
        case 401, 403: throw ScoutError.rejected
        case 409: throw ScoutError.changed
        default: throw ScoutError.unavailable
        }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        do { return try decoder.decode(T.self, from: data) }
        catch { throw ScoutError.invalid }
    }
    func activity() async throws -> Activity { try await fetch("activity") }
    func state() async throws -> Counts { try await fetch("state") }
    func picks() async throws -> [Pick] { try await fetch("picks?status=new&sort=score") }
    func scores() async throws -> Board { try await fetch("bench/leaderboard") }
    func send(_ command: Command) async throws -> Ticket {
        let reply: Reply = try await fetch(command == .run ? "run-request" : "drive-request", command: command)
        guard reply.ok, let ticket = command == .run ? reply.runRequest : reply.driveRequest else { throw ScoutError.invalid }
        return ticket
    }
}
