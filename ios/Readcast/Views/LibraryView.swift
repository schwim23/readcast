import SwiftUI

struct LibraryView: View {
    @Environment(LibraryStore.self) private var library
    @Environment(DownloadManager.self) private var downloads
    @Environment(AudioPlayer.self) private var player

    @State private var filter: Filter = .unread
    @State private var showingAdd = false
    @State private var showingSettings = false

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
            .listStyle(.plain)
            .navigationTitle("Readcast")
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
                ToolbarItem(placement: .topBarTrailing) {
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
            .sheet(isPresented: $showingSettings) {
                NavigationStack { SettingsView(isOnboarding: false) { showingSettings = false } }
            }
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
