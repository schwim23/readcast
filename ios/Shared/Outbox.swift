import Foundation

/// Links shared while the server was unreachable (no Tailscale, no signal).
/// The share extension adds them; the app sends them the next time it opens.
enum Outbox {
    struct Item: Codable, Equatable {
        let url: URL
        let title: String?
        let addedAt: Date
    }

    private static var fileURL: URL { AppConfig.containerURL.appendingPathComponent("outbox.json") }

    static func load() -> [Item] {
        guard let data = try? Data(contentsOf: fileURL) else { return [] }
        return (try? JSONDecoder().decode([Item].self, from: data)) ?? []
    }

    private static func store(_ items: [Item]) {
        if let data = try? JSONEncoder().encode(items) {
            try? data.write(to: fileURL, options: .atomic)
        }
    }

    static func add(url: URL, title: String?) {
        var items = load()
        guard !items.contains(where: { $0.url == url }) else { return }
        items.append(Item(url: url, title: title, addedAt: .now))
        store(items)
    }

    /// Sends everything waiting. Returns how many were sent.
    @discardableResult
    static func flush(using api: APIClient) async -> Int {
        let items = load()
        guard !items.isEmpty else { return 0 }
        var remaining: [Item] = []
        for item in items {
            do { _ = try await api.save(url: item.url, title: item.title) } catch { remaining.append(item) }
        }
        store(remaining)
        return items.count - remaining.count
    }
}
