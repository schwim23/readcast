import SwiftUI

struct LibraryView: View {
    @Environment(LibraryStore.self) private var library
    @Environment(DownloadManager.self) private var downloads
    @Environment(AudioPlayer.self) private var player

    @State private var filter: Filter = .unread
    @State private var showingAdd = false
    @State private var showingSettings = false
    @State private var showingAsk = false
    @State private var query = ""
    @State private var hits: [SearchHit]?
    @State private var searchError: String?

    private var searching: Bool { !query.trimmingCharacters(in: .whitespaces).isEmpty }

    enum Filter: String, CaseIterable {
        case unread = "Unread", all = "All", downloaded = "Offline"
    }

    private var visible: [Article] {
        switch filter {
        case .unread: library.articles.filter { !$0.isRead }
        case .all: library.articles
        case .downloaded: library.articles.filter { downloads.isDownloaded($0) }
        }
    }

    var body: some View {
        NavigationStack {
            List {
                if searching {
                    searchResults
                } else {
                    libraryRows
                }
            }
            .listStyle(.plain)
            .navigationTitle("Readcast")
            .searchable(text: $query, prompt: "Search everything you've saved")
            .task(id: query) { await search() }
            .navigationDestination(for: String.self) { id in
                ArticleDetailView(articleID: id)
            }
            .toolbar {
                ToolbarItem(placement: .topBarLeading) {
                    Button { showingSettings = true } label: { Image(systemName: "gearshape") }
                }
                ToolbarItem(placement: .principal) {
                    Picker("Filter", selection: $filter) {
                        ForEach(Filter.allCases, id: \.self) { Text($0.rawValue) }
                    }
                    .pickerStyle(.segmented)
                    .frame(width: 240)
                }
                ToolbarItemGroup(placement: .topBarTrailing) {
                    Button { showingAsk = true } label: { Image(systemName: "sparkle.magnifyingglass") }
                        .accessibilityLabel("Ask your library")
                    Button { showingAdd = true } label: { Image(systemName: "plus") }
                }
            }
            .refreshable { await library.refresh() }
            .task { await library.refresh() }
            .task(id: library.hasWorkInProgress) {
                // While anything is being processed, check back every few seconds.
                while library.hasWorkInProgress, !Task.isCancelled {
                    try? await Task.sleep(for: .seconds(4))
                    await library.refresh()
                }
            }
            .safeAreaInset(edge: .bottom) {
                if player.article != nil { PlayerBar() }
            }
            .sheet(isPresented: $showingAdd) { AddLinkView() }
            .sheet(isPresented: $showingAsk) { DiscussView() }
            .sheet(isPresented: $showingSettings) {
                NavigationStack { SettingsView(isOnboarding: false) { showingSettings = false } }
            }
        }
    }

    // MARK: search

    @ViewBuilder private var searchResults: some View {
        if let searchError {
            Label(searchError, systemImage: "exclamationmark.triangle")
                .font(.footnote)
                .foregroundStyle(.secondary)
        } else if let hits {
            if hits.isEmpty {
                ContentUnavailableView {
                    Label("No matches", systemImage: "magnifyingglass")
                } description: {
                    Text("Nothing you've saved mentions that. Ask your library to look by meaning instead.")
                } actions: {
                    Button("Ask your library") { showingAsk = true }
                }
                .listRowSeparator(.hidden)
            }
            ForEach(hits, id: \.article.id) { hit in
                NavigationLink(value: hit.article.id) {
                    VStack(alignment: .leading, spacing: 4) {
                        ArticleRow(article: library.article(hit.article.id) ?? hit.article)
                        if !hit.snippet.isEmpty {
                            Text(Self.snippet(hit.snippet))
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(3)
                        }
                    }
                }
            }
        } else {
            HStack { Spacer(); ProgressView(); Spacer() }
                .listRowSeparator(.hidden)
        }
    }

    private func search() async {
        let q = query.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty else { hits = nil; searchError = nil; return }
        try? await Task.sleep(for: .milliseconds(300))  // wait for typing to pause
        guard !Task.isCancelled, let api = library.api else { return }
        do {
            let results = try await api.search(q)
            guard !Task.isCancelled else { return }
            results.items.forEach { library.remember($0.article) }
            hits = results.items
            searchError = nil
        } catch is CancellationError {
        } catch {
            if !Task.isCancelled { searchError = error.localizedDescription }
        }
    }

    /// Matched words come wrapped in ** **; show them bold. Only bold is honored.
    private static func snippet(_ text: String) -> AttributedString {
        var out = AttributedString()
        for (i, part) in text.components(separatedBy: "**").enumerated() {
            var piece = AttributedString(part)
            if i % 2 == 1 { piece.font = .caption.bold() }
            out += piece
        }
        return out
    }

    // MARK: library

    @ViewBuilder private var libraryRows: some View {
        if let message = library.errorMessage {
            Label(message, systemImage: library.isOffline ? "wifi.slash" : "exclamationmark.triangle")
                .font(.footnote)
                .foregroundStyle(.secondary)
        }
        ForEach(visible) { article in
            NavigationLink(value: article.id) {
                ArticleRow(article: article)
            }
            .swipeActions(edge: .trailing) {
                Button(role: .destructive) {
                    downloads.remove(article.id)
                    Task { await library.delete(article) }
                } label: { Label("Delete", systemImage: "trash") }
            }
            .swipeActions(edge: .leading) {
                Button {
                    Task { await library.setRead(article, !article.isRead) }
                } label: {
                    Label(article.isRead ? "Unread" : "Read",
                          systemImage: article.isRead ? "envelope.badge" : "checkmark")
                }
                .tint(.blue)
                if article.audioFull != nil, !downloads.isDownloaded(article), let api = library.api {
                    Button {
                        Task { await downloads.download(article, api: api) }
                    } label: { Label("Download", systemImage: "arrow.down.circle") }
                        .tint(.green)
                }
            }
        }
        if visible.isEmpty, !library.isLoading {
            ContentUnavailableView(
                filter == .downloaded ? "Nothing offline yet" : "Nothing saved yet",
                systemImage: "text.badge.plus",
                description: Text("Share a link from Safari or any app to Readcast, or tap +.")
            )
            .listRowSeparator(.hidden)
        }
    }
}

struct ArticleRow: View {
    let article: Article
    @Environment(DownloadManager.self) private var downloads

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(article.displayTitle)
                .font(.headline)
                .lineLimit(2)
                .foregroundStyle(article.isRead ? .secondary : .primary)
            HStack(spacing: 6) {
                if let site = article.siteName ?? article.host {
                    Text(site).lineLimit(1)
                }
                if article.status == .ready {
                    if let audio = article.audioFull {
                        Text("· \(audio.seconds.minutesLabel) listen")
                    } else if let mins = article.readingMinutes {
                        Text("· \(mins) min read")
                    }
                }
                Spacer(minLength: 0)
                statusBadge
            }
            .font(.caption)
            .foregroundStyle(.secondary)
        }
        .padding(.vertical, 2)
    }

    @ViewBuilder private var statusBadge: some View {
        if article.status.isWorking {
            HStack(spacing: 4) {
                ProgressView().controlSize(.mini)
                Text(article.status.label)
            }
        } else if article.status == .failed {
            Label("Failed", systemImage: "exclamationmark.circle").foregroundStyle(.red)
        } else if downloads.isDownloading(article) {
            ProgressView().controlSize(.mini)
        } else if downloads.isDownloaded(article) {
            Image(systemName: "arrow.down.circle.fill").foregroundStyle(.green)
        }
    }
}
