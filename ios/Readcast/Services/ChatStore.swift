import Foundation
import Observation

/// Discuss for one article, or for the whole library: its conversations, the open thread,
/// and the answer being streamed. Questions go to the server, which asks Claude with the
/// article as context (or with tools to search and read the library), plus web search for
/// anything that doesn't cover.
@MainActor
@Observable
final class ChatStore {
    let scope: ChatScope
    private(set) var conversations: [Conversation] = []
    private(set) var conversationID: String?
    private(set) var messages: [ChatMessage] = []
    private(set) var streamingText = ""
    private(set) var status: String?
    private(set) var isSending = false
    var errorMessage: String?

    /// Called with each piece of answer text as it streams, and with nil when the answer ends.
    @ObservationIgnored var onAnswerText: ((String?) -> Void)?

    @ObservationIgnored private var sendTask: Task<Void, Never>?

    init(scope: ChatScope) { self.scope = scope }

    var api: APIClient? { APIClient.shared }

    func load() async {
        guard let api else { return }
        do {
            conversations = try await api.conversations(scope)
            if conversationID == nil, let latest = conversations.first {
                await open(latest.id)
            }
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func open(_ id: String) async {
        guard let api else { return }
        do {
            let detail = try await api.conversation(id)
            conversationID = detail.id
            messages = detail.messages
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func startNew() {
        cancel()
        conversationID = nil
        messages = []
    }

    func deleteCurrent() async {
        guard let api, let id = conversationID else { return }
        do {
            try await api.deleteConversation(id)
            conversations.removeAll { $0.id == id }
            startNew()
        } catch {
            errorMessage = error.localizedDescription
        }
    }

    func cancel() {
        sendTask?.cancel()
        sendTask = nil
    }

    /// Sends a question. `voice` asks for a short, speakable answer.
    func send(_ question: String, voice: Bool) {
        let text = question.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty, !isSending, let api else { return }
        isSending = true
        errorMessage = nil
        streamingText = ""
        status = "Thinking…"
        // Shown at once; replaced by the saved copy when the server reloads the thread.
        let pendingID = -(messages.count + 1)
        messages.append(ChatMessage(id: pendingID, role: "user", text: text, sources: [], voice: voice,
                                    createdAt: ""))
        sendTask = Task {
            defer {
                isSending = false
                status = nil
                streamingText = ""
                onAnswerText?(nil)
            }
            do {
                for try await event in api.chat(scope, message: text,
                                                conversationID: conversationID, voice: voice) {
                    if Task.isCancelled { return }
                    switch event {
                    case let .conversation(id, title):
                        if conversationID == nil {
                            conversationID = id
                            conversations.insert(Conversation(id: id, articleId: scope.articleID, title: title,
                                                              messageCount: 0, createdAt: "", updatedAt: ""), at: 0)
                        }
                    case let .status(s):
                        status = s
                    case let .delta(piece):
                        status = nil
                        streamingText += piece
                        onAnswerText?(piece)
                    case let .done(message):
                        messages.append(message)
                    case let .failed(reason):
                        errorMessage = reason
                    }
                }
            } catch is CancellationError {
            } catch {
                errorMessage = error.localizedDescription
            }
        }
    }
}
