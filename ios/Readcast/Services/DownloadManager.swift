import Foundation
import Observation

/// Keeps audio and article text on the phone for offline playback and reading.
/// Files live in Application Support/Offline/<id>/{full.m4a, summary.m4a, article.txt}.
@MainActor
@Observable
final class DownloadManager {
    private(set) var inFlight: Set<String> = []   // "<id>/<kind>"
    private(set) var lastError: String?
    private(set) var version = 0                   // bumps when files change, so views refresh

    private let root: URL = {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        let url = base.appendingPathComponent("Offline", isDirectory: true)
        try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        var mutable = url
        try? mutable.setResourceValues(values)
        return url
    }()

    private func folder(_ id: String) -> URL { root.appendingPathComponent(id, isDirectory: true) }

    func audioURL(_ id: String, _ kind: AudioKind) -> URL {
        folder(id).appendingPathComponent("\(kind.rawValue).m4a")
    }

    func textURL(_ id: String) -> URL { folder(id).appendingPathComponent("article.txt") }

    func localAudio(_ id: String, _ kind: AudioKind) -> URL? {
        _ = version
        let url = audioURL(id, kind)
        return FileManager.default.fileExists(atPath: url.path()) ? url : nil
    }

    func localText(_ id: String) -> String? {
        try? String(contentsOf: textURL(id), encoding: .utf8)
    }

    func isDownloaded(_ article: Article) -> Bool {
        guard article.audioFull != nil else { return false }
        return localAudio(article.id, .full) != nil
    }

    func isDownloading(_ article: Article) -> Bool {
        inFlight.contains { $0.hasPrefix(article.id + "/") }
    }

    /// Downloads every audio file the article has, plus its text.
    func download(_ article: Article, api: APIClient) async {
        lastError = nil
        try? FileManager.default.createDirectory(at: folder(article.id), withIntermediateDirectories: true)
        for kind in AudioKind.allCases where article.audio(kind) != nil && localAudio(article.id, kind) == nil {
            let key = "\(article.id)/\(kind.rawValue)"
            inFlight.insert(key)
            defer { inFlight.remove(key) }
            do {
                let (tmp, resp) = try await api.session.download(for: try api.audioRequest(article.id, kind: kind))
                guard (resp as? HTTPURLResponse)?.statusCode == 200 else { throw APIError.badResponse }
                let dest = audioURL(article.id, kind)
                try? FileManager.default.removeItem(at: dest)
                try FileManager.default.moveItem(at: tmp, to: dest)
            } catch {
                lastError = "Download failed: \(error.localizedDescription)"
            }
        }
        if localText(article.id) == nil, let text = try? await api.text(article.id) {
            try? text.write(to: textURL(article.id), atomically: true, encoding: .utf8)
        }
        version += 1
    }

    func cacheText(_ text: String, for id: String) {
        try? FileManager.default.createDirectory(at: folder(id), withIntermediateDirectories: true)
        try? text.write(to: textURL(id), atomically: true, encoding: .utf8)
    }

    func remove(_ id: String) {
        try? FileManager.default.removeItem(at: folder(id))
        version += 1
    }

    func removeAll() {
        try? FileManager.default.removeItem(at: root)
        try? FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        version += 1
    }

    var totalBytes: Int64 {
        _ = version
        guard let e = FileManager.default.enumerator(at: root, includingPropertiesForKeys: [.fileSizeKey]) else { return 0 }
        var total: Int64 = 0
        for case let url as URL in e {
            total += Int64((try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0)
        }
        return total
    }
}
