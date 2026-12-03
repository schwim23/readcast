import Foundation

/// Things shared while the server was unreachable (no Tailscale, no signal): links,
/// captured pages and text. The share extension adds them; the app sends them the next
/// time it opens. Captured pages and text are kept in files beside the list, since they
/// can be large.
enum Outbox {
    struct Item: Codable, Equatable {
        let url: URL?
        let title: String?
        let addedAt: Date
        var contentFile: String?   // file name in the outbox folder
        var contentIsHTML: Bool?   // true: captured page; false: plain text
    }

    private static var fileURL: URL { AppConfig.containerURL.appendingPathComponent("outbox.json") }
    private static var folder: URL { AppConfig.containerURL.appendingPathComponent("outbox", isDirectory: true) }

    static func load() -> [Item] {
        guard let data = try? Data(contentsOf: fileURL) else { return [] }
        return (try? JSONDecoder().decode([Item].self, from: data)) ?? []
    }

    private static func store(_ items: [Item]) {
        if let data = try? JSONEncoder().encode(items) {
            try? data.write(to: fileURL, options: .atomic)
        }
    }

    static func add(url: URL?, title: String?, html: String? = nil, text: String? = nil) {
        var items = load()
        let content = html ?? text
        // A newer capture of the same link replaces an older plain link.
        if let url, let i = items.firstIndex(where: { $0.url == url }) {
            if content == nil { return }
            removeFile(items[i])
            items.remove(at: i)
        }
        var item = Item(url: url, title: title, addedAt: .now)
        if let content, let data = content.data(using: .utf8) {
            try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            let name = UUID().uuidString + (html != nil ? ".html" : ".txt")
            if (try? data.write(to: folder.appendingPathComponent(name), options: .atomic)) != nil {
                item.contentFile = name
                item.contentIsHTML = html != nil
            } else if url == nil {
                return  // couldn't keep the text and there's no link to fall back on
            }
        }
        items.append(item)
        store(items)
    }

    /// Sends everything waiting. Returns how many were sent.
    @discardableResult
    static func flush(using api: APIClient) async -> Int {
        let items = load()
        guard !items.isEmpty else { return 0 }
        var remaining: [Item] = []
        for item in items {
            let content = item.contentFile.flatMap { try? String(contentsOf: folder.appendingPathComponent($0), encoding: .utf8) }
            let isHTML = item.contentIsHTML ?? false
            do {
                _ = try await api.save(url: item.url, title: item.title,
                                       html: isHTML ? content : nil, text: isHTML ? nil : content)
                removeFile(item)
            } catch {
                remaining.append(item)
            }
        }
        store(remaining)
        return items.count - remaining.count
    }

    private static func removeFile(_ item: Item) {
        if let name = item.contentFile { try? FileManager.default.removeItem(at: folder.appendingPathComponent(name)) }
    }
}
