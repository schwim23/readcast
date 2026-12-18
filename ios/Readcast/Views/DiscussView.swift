import SwiftUI

/// Talk with Claude about one article, or across the whole library, by typing or by voice.
struct DiscussView: View {
    let scope: ChatScope
    private let heading: String
    private let intro: String

    @Environment(AudioPlayer.self) private var player
    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL
    @State private var chat: ChatStore
    @State private var voice = VoiceChat()
    @State private var draft = ""
    @State private var path: [String] = []  // saved items opened from an answer's sources
    @FocusState private var inputFocused: Bool

    init(article: Article) {
        scope = .article(article.id)
        heading = article.displayTitle
        intro = "Ask anything about this article. Answers start from the article, and Claude searches the web for what it doesn't cover."
        _chat = State(initialValue: ChatStore(scope: scope))
    }

    /// Questions across everything saved.
    init() {
        scope = .library
        heading = "Ask your library"
        intro = "Ask across everything you've saved: \u{201C}What have I read about batteries?\u{201D}, \u{201C}What did I save this week?\u{201D}, \u{201C}Compare what my saves say about rate cuts.\u{201D} Answers name the saves they draw on; tap one to open it."
        _chat = State(initialValue: ChatStore(scope: scope))
    }

    var body: some View {
        NavigationStack(path: $path) {
            VStack(spacing: 0) {
                messageList
                Divider()
                voiceBar
                inputBar
            }
            .navigationTitle(scope == .library ? "Ask your library" : "Discuss")
            .navigationBarTitleDisplayMode(.inline)
            .navigationDestination(for: String.self) { id in ArticleDetailView(articleID: id) }
            .toolbar { toolbar }
            .task {
                wire()
                await chat.load()
            }
            .onDisappear {
                chat.cancel()
                voice.endConversation()
            }
            .alert("Discuss", isPresented: Binding(
                get: { chat.errorMessage != nil || voice.errorMessage != nil },
                set: { if !$0 { chat.errorMessage = nil; voice.errorMessage = nil } })
            ) {
                Button("OK", role: .cancel) {}
            } message: {
                Text(chat.errorMessage ?? voice.errorMessage ?? "")
            }
        }
    }

    // MARK: pieces

    private var messageList: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    if chat.messages.isEmpty && !chat.isSending {
                        VStack(alignment: .leading, spacing: 8) {
                            Text(heading).font(.headline)
                            Text(intro).foregroundStyle(.secondary)
                        }
                        .padding(.vertical, 24)
                    }
                    ForEach(chat.messages) { message in
                        MessageBubble(message: message, open: { openURL($0) }, openSaved: { path.append($0) })
                            .id(message.id)
                    }
                    if chat.isSending {
                        VStack(alignment: .leading, spacing: 6) {
                            if !chat.streamingText.isEmpty {
                                Text(chat.streamingText)
                                    .padding(12)
                                    .background(.thinMaterial, in: RoundedRectangle(cornerRadius: 14))
                            }
                            if let status = chat.status {
                                Label(status, systemImage: "ellipsis").font(.footnote).foregroundStyle(.secondary)
                            }
                        }
                        .id("streaming")
                    }
                }
                .padding()
            }
            .onChange(of: chat.messages.count) { _, _ in scrollToEnd(proxy) }
            .onChange(of: chat.streamingText) { _, _ in scrollToEnd(proxy) }
        }
    }

    private var voiceBar: some View {
        HStack(spacing: 12) {
            Toggle(isOn: $voice.readAnswersAloud) { Label("Read answers aloud", systemImage: "speaker.wave.2") }
                .toggleStyle(.button)
                .font(.footnote)
            Spacer()
            if voice.phase != .idle {
                Text(phaseLabel).font(.footnote).foregroundStyle(.secondary)
            }
            Button {
                voice.toggleConversation(pausing: player)
            } label: {
                Label(voice.isConversationOn ? "End talk" : "Talk",
                      systemImage: voice.isConversationOn ? "stop.circle.fill" : "waveform")
            }
            .buttonStyle(.borderedProminent)
            .tint(voice.isConversationOn ? .red : .accentColor)
            .font(.footnote)
        }
        .padding(.horizontal)
        .padding(.top, 8)
    }

    private var inputBar: some View {
        HStack(alignment: .bottom, spacing: 8) {
            Button {
                voice.tapMic(pausing: player)
            } label: {
                Image(systemName: voice.phase == .listening ? "mic.fill" : "mic")
                    .font(.title3)
                    .frame(width: 36, height: 36)
            }
            .accessibilityLabel(voice.phase == .listening ? "Stop listening" : "Ask by voice")

            TextField(scope == .library ? "Ask about anything you've saved…" : "Ask about this article…",
                      text: voice.phase == .listening ? .constant(voice.transcript) : $draft,
                      axis: .vertical)
                .lineLimit(1...5)
                .textFieldStyle(.roundedBorder)
                .focused($inputFocused)
                .submitLabel(.send)
                .onSubmit(sendDraft)

            Button(action: sendDraft) {
                Image(systemName: "arrow.up.circle.fill").font(.title2)
            }
            .disabled(draft.trimmingCharacters(in: .whitespaces).isEmpty || chat.isSending)
            .accessibilityLabel("Send")
        }
        .padding()
    }

    @ToolbarContentBuilder private var toolbar: some ToolbarContent {
        ToolbarItem(placement: .cancellationAction) {
            Button("Done") { dismiss() }
        }
        ToolbarItem(placement: .primaryAction) {
            Menu {
                Button { chat.startNew() } label: { Label("New conversation", systemImage: "square.and.pencil") }
                if !chat.conversations.isEmpty {
                    Section("Conversations") {
                        ForEach(chat.conversations) { c in
                            Button(c.title) { Task { await chat.open(c.id) } }
                        }
                    }
                }
                if chat.conversationID != nil {
                    Button(role: .destructive) { Task { await chat.deleteCurrent() } } label: {
                        Label("Delete conversation", systemImage: "trash")
                    }
                }
            } label: { Image(systemName: "bubble.left.and.bubble.right") }
        }
    }

    // MARK: actions

    private var phaseLabel: String {
        switch voice.phase {
        case .listening: "Listening…"
        case .thinking: "Thinking…"
        case .speaking: "Speaking… tap the mic to interrupt"
        case .idle: ""
        }
    }

    private func wire() {
        chat.onAnswerText = { [weak voice, weak chat] piece in voice?.answerText(piece, api: chat?.api) }
        voice.onQuestion = { [weak chat, weak voice] question in
            voice?.questionSent()
            chat?.send(question, voice: true)
        }
    }

    private func sendDraft() {
        let text = draft
        draft = ""
        if voice.readAnswersAloud { voice.questionSent() }
        chat.send(text, voice: voice.readAnswersAloud)
    }

    private func scrollToEnd(_ proxy: ScrollViewProxy) {
        withAnimation(.easeOut(duration: 0.2)) {
            if chat.isSending { proxy.scrollTo("streaming", anchor: .bottom) }
            else if let last = chat.messages.last { proxy.scrollTo(last.id, anchor: .bottom) }
        }
    }
}

private struct MessageBubble: View {
    let message: ChatMessage
    let open: (URL) -> Void
    let openSaved: (String) -> Void

    var body: some View {
        HStack {
            if message.isUser { Spacer(minLength: 40) }
            VStack(alignment: .leading, spacing: 8) {
                Text(rendered)
                    .textSelection(.enabled)
                if !message.sources.isEmpty {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Sources").font(.caption.bold()).foregroundStyle(.secondary)
                        ForEach(message.sources, id: \.self) { s in
                            if let id = s.articleId {
                                Button { openSaved(id) } label: {
                                    Label(s.title, systemImage: "doc.text").font(.caption).lineLimit(1)
                                }
                                .buttonStyle(.plain)
                                .foregroundStyle(.tint)
                            } else if let url = s.webURL {
                                Button { open(url) } label: {
                                    Label(s.title, systemImage: "link").font(.caption).lineLimit(1)
                                }
                                .buttonStyle(.plain)
                                .foregroundStyle(.tint)
                            }
                        }
                    }
                }
            }
            .padding(12)
            .foregroundStyle(message.isUser ? Color.white : Color.primary)
            .background(message.isUser ? AnyShapeStyle(Color.accentColor) : AnyShapeStyle(Material.thinMaterial),
                        in: RoundedRectangle(cornerRadius: 14))
            if !message.isUser { Spacer(minLength: 40) }
        }
    }

    /// Light Markdown (bold, bullets) for answers; plain text for questions.
    private var rendered: AttributedString {
        guard !message.isUser,
              let md = try? AttributedString(markdown: message.text,
                                             options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))
        else { return AttributedString(message.text) }
        return md
    }
}
