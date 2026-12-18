import SwiftUI

struct ArticleDetailView: View {
    let articleID: String

    @Environment(LibraryStore.self) private var library
    @Environment(DownloadManager.self) private var downloads
    @Environment(AudioPlayer.self) private var player
    @Environment(\.openURL) private var openURL

    @State private var tab: Tab = .summary
    @State private var fullText: String?
    @State private var textError: String?
    @State private var showDiscuss = false
    @State private var lookedUp = false

    enum Tab: String, CaseIterable { case summary = "Summary", article = "Article" }

    private var article: Article? { library.article(articleID) }

    var body: some View {
        if let article {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    header(article)
                    if article.status == .failed {
                        failed(article)
                    } else if article.status.isWorking {
                        Label(article.status.label, systemImage: "hourglass")
                            .foregroundStyle(.secondary)
                    }
                    listenButtons(article)
                    if article.status == .ready || article.status == .speaking {
                        Button { showDiscuss = true } label: {
                            Label("Discuss this article", systemImage: "bubble.left.and.text.bubble.right")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                    }
                    Picker("View", selection: $tab) {
                        ForEach(Tab.allCases, id: \.self) { Text($0.rawValue) }
                    }
                    .pickerStyle(.segmented)
                    content(article)
                }
                .padding()
            }
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { toolbar(article) }
            .task(id: article.status) { await loadText(article) }
            .sheet(isPresented: $showDiscuss) { DiscussView(article: article) }
            .safeAreaInset(edge: .bottom) {
                if player.article != nil { PlayerBar() }
            }
        } else if lookedUp {
            ContentUnavailableView("Article not found", systemImage: "doc.questionmark")
        } else {
            // Older than the newest 200 (opened from a search or a source): fetch it.
            ProgressView().task {
                _ = await library.load(articleID)
                lookedUp = true
            }
        }
    }

    // MARK: pieces

    private func header(_ a: Article) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(a.displayTitle).font(.title2.bold())
            let meta = [a.author, a.siteName ?? a.host, a.publishedAt].compactMap { $0 }.joined(separator: " · ")
            if !meta.isEmpty {
                Text(meta).font(.subheadline).foregroundStyle(.secondary)
            }
            if let mins = a.readingMinutes {
                Text("\(mins) min read").font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private func failed(_ a: Article) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Label(a.error ?? "Something went wrong.", systemImage: "exclamationmark.triangle")
                .foregroundStyle(.red)
            Button("Try again") { Task { await library.retry(a) } }
                .buttonStyle(.bordered)
        }
    }

    private func listenButtons(_ a: Article) -> some View {
        HStack(spacing: 12) {
            ForEach(AudioKind.allCases, id: \.self) { kind in
                if let audio = a.audio(kind) {
                    let current = player.article?.id == a.id && player.kind == kind
                    let button = Button {
                        if current { player.toggle() } else {
                            player.play(a, kind: kind, localURL: downloads.localAudio(a.id, kind), api: library.api)
                        }
                    } label: {
                        Label("\(kind.label) · \(audio.seconds.minutesLabel)",
                              systemImage: current && player.isPlaying ? "pause.fill" : "play.fill")
                            .frame(maxWidth: .infinity)
                    }
                    if kind == .full {
                        button.buttonStyle(.borderedProminent)
                    } else {
                        button.buttonStyle(.bordered)
                    }
                }
            }
        }
    }

    @ViewBuilder private func content(_ a: Article) -> some View {
        switch tab {
        case .summary:
            if let summary = a.summary {
                Text(summary).textSelection(.enabled)
            } else if let err = a.summaryError {
                Text("No summary: \(err)").foregroundStyle(.secondary)
            } else if a.status.isWorking {
                Text("The summary is on its way.").foregroundStyle(.secondary)
            } else {
                Text("No summary for this article.").foregroundStyle(.secondary)
            }
        case .article:
            if let fullText {
                Text(fullText).textSelection(.enabled).lineSpacing(4)
            } else if let textError {
                Text(textError).foregroundStyle(.secondary)
            } else {
                ProgressView()
            }
        }
    }

    @ToolbarContentBuilder private func toolbar(_ a: Article) -> some ToolbarContent {
        ToolbarItemGroup(placement: .topBarTrailing) {
            if downloads.isDownloading(a) {
                ProgressView()
            } else if downloads.isDownloaded(a) {
                Button { downloads.remove(a.id) } label: { Image(systemName: "arrow.down.circle.fill") }
                    .accessibilityLabel("Remove download")
            } else if a.audioFull != nil, let api = library.api {
                Button { Task { await downloads.download(a, api: api) } } label: {
                    Image(systemName: "arrow.down.circle")
                }
                .accessibilityLabel("Download for offline")
            }
            Menu {
                Button(a.isRead ? "Mark unread" : "Mark read") { Task { await library.setRead(a, !a.isRead) } }
                if let link = a.url.flatMap(URL.init(string:)) {
                    Button("Open original") { openURL(link) }
                    ShareLink(item: link)
                }
            } label: { Image(systemName: "ellipsis.circle") }
        }
    }

    private func loadText(_ a: Article) async {
        if let cached = downloads.localText(a.id) { fullText = cached; return }
        guard a.status == .ready || a.status == .speaking || a.status == .summarizing else {
            textError = a.status.isWorking ? "The text is on its way." : nil
            return
        }
        guard let api = library.api else { return }
        do {
            let text = try await api.text(a.id)
            fullText = text
            downloads.cacheText(text, for: a.id)
        } catch {
            textError = "Couldn't load the text. Download the article to read it offline."
        }
    }
}
