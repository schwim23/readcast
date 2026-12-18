import Foundation

enum APIError: LocalizedError {
    case notConfigured
    case badResponse
    case http(Int, String)

    var errorDescription: String? {
        switch self {
        case .notConfigured: "Add your server address and token in Settings."
        case .badResponse: "The server sent something unexpected."
        case .http(401, _): "The server rejected the token. Check it in Settings."
        case let .http(code, detail): detail.isEmpty ? "Server error \(code)." : detail
        }
    }
}

/// Talks to the Readcast backend server (usually over Tailscale).
struct APIClient {
    let config: ServerConfig
    var session: URLSession = .shared

    static var shared: APIClient? { AppConfig.serverConfig.map { APIClient(config: $0) } }

    private static let decoder: JSONDecoder = {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return d
    }()

    // MARK: requests

    func request(_ path: String, method: String = "GET", query: [URLQueryItem] = [],
                 body: [String: Any]? = nil, timeout: TimeInterval = 30) throws -> URLRequest {
        let base = config.baseURL.absoluteString.hasSuffix("/")
            ? String(config.baseURL.absoluteString.dropLast()) : config.baseURL.absoluteString
        guard var comps = URLComponents(string: base + path) else { throw APIError.badResponse }
        if !query.isEmpty { comps.queryItems = query }
        guard let url = comps.url else { throw APIError.badResponse }
        var req = URLRequest(url: url, timeoutInterval: timeout)
        req.httpMethod = method
        req.setValue("Bearer \(config.token)", forHTTPHeaderField: "Authorization")
        if let body {
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return req
    }

    private func send(_ req: URLRequest) async throws -> Data {
        let (data, resp) = try await session.data(for: req)
        guard let http = resp as? HTTPURLResponse else { throw APIError.badResponse }
        guard (200..<300).contains(http.statusCode) else {
            let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"]
            throw APIError.http(http.statusCode, detail as? String ?? "")
        }
        return data
    }

    private func decode<T: Decodable>(_ type: T.Type, _ req: URLRequest) async throws -> T {
        try Self.decoder.decode(T.self, from: try await send(req))
    }

    // MARK: endpoints

    func health() async throws -> Health {
        try await decode(Health.self, request("/health", timeout: 10))
    }

    /// Saves a link (the server fetches it), a link plus the page as Safari rendered it
    /// (`html`: signed in past paywalls you subscribe to), or plain `text` with no link.
    func save(url: URL?, title: String? = nil, html: String? = nil, text: String? = nil,
              timeout: TimeInterval = 30) async throws -> Article {
        var body: [String: Any] = [:]
        if let url { body["url"] = url.absoluteString }
        if let title, !title.isEmpty { body["title"] = String(title.prefix(500)) }
        if let html, !html.isEmpty { body["html"] = html } else if let text, !text.isEmpty { body["text"] = text }
        return try await decode(Article.self, request("/api/articles", method: "POST", body: body, timeout: timeout))
    }

    func list(limit: Int = 200, unreadOnly: Bool = false) async throws -> ArticleList {
        var q = [URLQueryItem(name: "limit", value: String(limit))]
        if unreadOnly { q.append(URLQueryItem(name: "unread", value: "true")) }
        return try await decode(ArticleList.self, request("/api/articles", query: q))
    }

    func article(_ id: String) async throws -> Article {
        try await decode(Article.self, request("/api/articles/\(id)"))
    }

    func text(_ id: String) async throws -> String {
        String(decoding: try await send(request("/api/articles/\(id)/text")), as: UTF8.self)
    }

    func update(_ id: String, isRead: Bool? = nil, progressSeconds: Double? = nil) async throws -> Article {
        var body: [String: Any] = [:]
        if let isRead { body["is_read"] = isRead }
        if let progressSeconds { body["progress_seconds"] = progressSeconds }
        return try await decode(Article.self, request("/api/articles/\(id)", method: "PATCH", body: body))
    }

    func retry(_ id: String) async throws -> Article {
        try await decode(Article.self, request("/api/articles/\(id)/retry", method: "POST"))
    }

    func delete(_ id: String) async throws {
        _ = try await send(request("/api/articles/\(id)", method: "DELETE"))
    }

    func audioRequest(_ id: String, kind: AudioKind) throws -> URLRequest {
        try request("/api/articles/\(id)/audio/\(kind.rawValue)", timeout: 300)
    }

    // MARK: Discuss

    func conversations(_ scope: ChatScope) async throws -> [Conversation] {
        try await decode([Conversation].self, request(scope.conversationsPath))
    }

    /// Full-text search over everything saved (titles, summaries and text), best match first.
    func search(_ query: String, limit: Int = 30) async throws -> SearchResults {
        try await decode(SearchResults.self, request("/api/search", query: [
            URLQueryItem(name: "q", value: String(query.prefix(300))),
            URLQueryItem(name: "limit", value: String(limit)),
        ]))
    }

    func conversation(_ id: String) async throws -> ConversationDetail {
        try await decode(ConversationDetail.self, request("/api/conversations/\(id)"))
    }

    func deleteConversation(_ id: String) async throws {
        _ = try await send(request("/api/conversations/\(id)", method: "DELETE"))
    }

    /// Speaks a sentence or two with the server's voice (Kokoro by default). Returns WAV or MP3 data.
    func speak(_ text: String) async throws -> Data {
        try await send(request("/api/speak", method: "POST", body: ["text": String(text.prefix(1500))], timeout: 60))
    }

    /// Asks a question and streams the answer as server-sent events.
    func chat(_ scope: ChatScope, message: String, conversationID: String?, voice: Bool) -> AsyncThrowingStream<ChatEvent, Error> {
        AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    var body: [String: Any] = ["message": message, "voice": voice]
                    if let conversationID { body["conversation_id"] = conversationID }
                    // Library questions can take several searches and reads: allow longer.
                    var req = try request(scope.chatPath, method: "POST", body: body, timeout: 300)
                    req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
                    let (bytes, resp) = try await session.bytes(for: req)
                    guard let http = resp as? HTTPURLResponse else { throw APIError.badResponse }
                    guard (200..<300).contains(http.statusCode) else {
                        var data = Data()
                        for try await byte in bytes { data.append(byte) }
                        let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"]
                        throw APIError.http(http.statusCode, detail as? String ?? "")
                    }
                    var event = ""
                    for try await line in bytes.lines {  // blank separator lines are skipped by .lines
                        if line.hasPrefix("event: ") {
                            event = String(line.dropFirst(7))
                        } else if line.hasPrefix("data: "), let parsed = Self.chatEvent(event, Data(line.dropFirst(6).utf8)) {
                            continuation.yield(parsed)
                        }
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    private static func chatEvent(_ name: String, _ data: Data) -> ChatEvent? {
        let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
        switch name {
        case "conversation":
            return .conversation(id: obj["id"] as? String ?? "", title: obj["title"] as? String ?? "")
        case "status": return .status(obj["text"] as? String ?? "")
        case "delta": return .delta(obj["text"] as? String ?? "")
        case "error": return .failed(obj["message"] as? String ?? "Something went wrong.")
        case "done":
            struct Done: Decodable { let message: ChatMessage }
            return (try? decoder.decode(Done.self, from: data)).map { .done($0.message) }
        default: return nil
        }
    }
}
