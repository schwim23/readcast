import Foundation

/// Mirrors the backend's ArticleOut (snake_case on the wire).
struct Article: Codable, Identifiable, Hashable {
    let id: String
    let sourceType: String
    let url: String?
    let title: String?
    let siteName: String?
    let author: String?
    let publishedAt: String?
    let wordCount: Int?
    let readingMinutes: Int?
    let status: Status
    let error: String?
    let summary: String?
    let summaryError: String?
    let audioFull: AudioInfo?
    let audioSummary: AudioInfo?
    var isRead: Bool
    var progressSeconds: Double
    let createdAt: String
    let updatedAt: String

    enum Status: String, Codable {
        case queued, fetching, summarizing, speaking, ready, failed

        var isWorking: Bool { [.queued, .fetching, .summarizing, .speaking].contains(self) }

        var label: String {
            switch self {
            case .queued: "Queued"
            case .fetching: "Fetching…"
            case .summarizing: "Summarizing…"
            case .speaking: "Recording audio…"
            case .ready: "Ready"
            case .failed: "Failed"
            }
        }
    }

    var displayTitle: String { title ?? url ?? "Untitled" }

    var host: String? {
        guard let url, let host = URL(string: url)?.host() else { return nil }
        return host.hasPrefix("www.") ? String(host.dropFirst(4)) : host
    }

    func audio(_ kind: AudioKind) -> AudioInfo? {
        kind == .full ? audioFull : audioSummary
    }
}

struct AudioInfo: Codable, Hashable {
    let url: String
    let seconds: Double
    let bytes: Int
}

enum AudioKind: String, Codable, CaseIterable {
    case summary, full

    var label: String { self == .full ? "Article" : "Summary" }
}

struct ArticleList: Codable {
    let items: [Article]
    let total: Int
}

struct Health: Codable {
    let ok: Bool
    let version: String
    let ttsEngine: String
    let summarizer: String
    let chat: String?  // "anthropic" or "none"; absent on older servers
}

// MARK: Discuss (chat about an article, or the whole library)

/// What a conversation is about: one article, or everything saved.
enum ChatScope: Hashable {
    case article(String)
    case library

    var conversationsPath: String {
        switch self {
        case let .article(id): "/api/articles/\(id)/conversations"
        case .library: "/api/library/conversations"
        }
    }

    var chatPath: String {
        switch self {
        case let .article(id): "/api/articles/\(id)/chat"
        case .library: "/api/library/chat"
        }
    }

    var articleID: String? {
        if case let .article(id) = self { return id }
        return nil
    }
}

struct ChatSource: Codable, Hashable {
    let url: String  // empty for a saved note with no link
    let title: String
    let articleId: String?  // set when the source is something in the library

    /// A web page to open in the browser (saved items open in Readcast instead).
    var webURL: URL? {
        guard let url = URL(string: url), ["http", "https"].contains(url.scheme ?? "") else { return nil }
        return url
    }
}

struct ChatMessage: Codable, Identifiable, Hashable {
    let id: Int
    let role: String  // "user" or "assistant"
    let text: String
    let sources: [ChatSource]
    let voice: Bool
    let createdAt: String

    var isUser: Bool { role == "user" }
}

struct Conversation: Codable, Identifiable, Hashable {
    let id: String
    let articleId: String?  // nil: a conversation about the whole library
    let title: String
    let messageCount: Int
    let createdAt: String
    let updatedAt: String
}

struct ConversationDetail: Codable {
    let id: String
    let articleId: String?
    let title: String
    let messages: [ChatMessage]
}

// MARK: Search

struct SearchHit: Codable, Hashable {
    let article: Article
    let snippet: String  // the best-matching passage; matched words are wrapped in ** **
}

struct SearchResults: Codable {
    let query: String
    let items: [SearchHit]
}

/// One server-sent event from POST /api/articles/{id}/chat or /api/library/chat.
enum ChatEvent {
    case conversation(id: String, title: String)
    case status(String)
    case delta(String)
    case done(ChatMessage)
    case failed(String)
}

extension TimeInterval {
    /// 754 -> "12:34", 3725 -> "1:02:05"
    var clock: String {
        guard isFinite, self >= 0 else { return "0:00" }
        let s = Int(self.rounded())
        return s >= 3600
            ? String(format: "%d:%02d:%02d", s / 3600, (s % 3600) / 60, s % 60)
            : String(format: "%d:%02d", s / 60, s % 60)
    }

    /// 754 -> "13 min"
    var minutesLabel: String { "\(max(1, Int((self / 60).rounded()))) min" }
}
