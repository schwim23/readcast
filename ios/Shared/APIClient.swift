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

    func save(url: URL, title: String? = nil, timeout: TimeInterval = 30) async throws -> Article {
        var body: [String: Any] = ["url": url.absoluteString]
        if let title, !title.isEmpty { body["title"] = title }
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
}
