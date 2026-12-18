import Foundation
import Observation

/// The list of saved articles. Cached on disk so the library (and anything
/// downloaded) still opens with no connection to the server.
@MainActor
@Observable
final class LibraryStore {
    private(set) var articles: [Article] = []
    /// Older items opened from a search or a Discuss source (the list holds the newest 200).
    private(set) var extras: [String: Article] = [:]
    private(set) var isLoading = false
    private(set) var isOffline = false
    var errorMessage: String?

    private let cacheURL: URL = FileManager.default
        .urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        .appendingPathComponent("library.json")

    private static let coder = (JSONEncoder(), JSONDecoder())

    init() {
        try? FileManager.default.createDirectory(at: cacheURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        if let data = try? Data(contentsOf: cacheURL),
           let cached = try? Self.coder.1.decode([Article].self, from: data) {
            articles = cached
        }
    }

    var api: APIClient? { APIClient.shared }
    var hasWorkInProgress: Bool { articles.contains { $0.status.isWorking } }

    func refresh() async {
        guard let api else { errorMessage = APIError.notConfigured.errorDescription; return }
        isLoading = true
        defer { isLoading = false }
        await Outbox.flush(using: api)
        do {
            articles = try await api.list().items
            isOffline = false
            errorMessage = nil
            persist()
        } catch let error as URLError {
            isOffline = true
            errorMessage = error.code == .notConnectedToInternet || error.code == .cannotFindHost
                || error.code == .timedOut || error.code == .cannotConnectToHost
                ? "Can't reach your server. Is Tailscale on?" : error.localizedDescription
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func save(_ url: URL) async -> Bool {
        guard let api else { errorMessage = APIError.notConfigured.errorDescription; return false }
        do {
            let article = try await api.save(url: url)
            upsert(article)
            return true
        } catch {
            Outbox.add(url: url, title: nil)
            errorMessage = "Saved offline; it will be sent when your server is reachable."
            return false
        }
    }

    /// Saves pasted text (a newsletter, a note) as an article to read or listen to.
    func saveText(_ text: String, title: String?) async -> Bool {
        guard let api else { errorMessage = APIError.notConfigured.errorDescription; return false }
        do {
            upsert(try await api.save(url: nil, title: title, text: text))
            return true
        } catch {
            Outbox.add(url: nil, title: title, text: text)
            errorMessage = "Saved offline; it will be sent when your server is reachable."
            return false
        }
    }

    func setRead(_ article: Article, _ read: Bool) async {
        guard let api else { return }
        if let updated = try? await api.update(article.id, isRead: read) { upsert(updated) }
    }

    func saveProgress(_ article: Article, seconds: Double) async {
        guard let api else { return }
        if let i = articles.firstIndex(where: { $0.id == article.id }) {
            articles[i].progressSeconds = seconds
        }
        _ = try? await api.update(article.id, progressSeconds: seconds)
        persist()
    }

    func retry(_ article: Article) async {
        guard let api else { return }
        do { upsert(try await api.retry(article.id)) } catch { errorMessage = error.localizedDescription }
    }

    func delete(_ article: Article) async {
        guard let api else { return }
        do {
            try await api.delete(article.id)
            articles.removeAll { $0.id == article.id }
            persist()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func article(_ id: String) -> Article? { articles.first { $0.id == id } ?? extras[id] }

    /// Keeps an item that isn't in the newest 200 so it can be opened.
    func remember(_ article: Article) {
        if !articles.contains(where: { $0.id == article.id }) { extras[article.id] = article }
    }

    /// Fetches one item from the server (one opened from a source, older than the list).
    func load(_ id: String) async -> Bool {
        guard let api else { return false }
        do {
            remember(try await api.article(id))
            return true
        } catch {
            return false
        }
    }

    private func upsert(_ article: Article) {
        if let i = articles.firstIndex(where: { $0.id == article.id }) {
            articles[i] = article
        } else {
            articles.insert(article, at: 0)
        }
        persist()
    }

    private func persist() {
        if let data = try? Self.coder.0.encode(articles) { try? data.write(to: cacheURL, options: .atomic) }
    }
}
