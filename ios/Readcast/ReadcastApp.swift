import SwiftUI

@main
struct ReadcastApp: App {
    @State private var library = LibraryStore()
    @State private var downloads = DownloadManager()
    @State private var player = AudioPlayer()
    @State private var isConfigured = AppConfig.serverConfig != nil
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            Group {
                if isConfigured {
                    LibraryView()
                } else {
                    NavigationStack {
                        SettingsView(isOnboarding: true) { isConfigured = true }
                    }
                }
            }
            .environment(library)
            .environment(downloads)
            .environment(player)
            .onAppear(perform: wirePlayer)
            .onChange(of: scenePhase) { _, phase in
                if phase == .active, isConfigured { Task { await library.refresh() } }
            }
        }
    }

    private func wirePlayer() {
        player.onProgress = { article, seconds in
            Task { await library.saveProgress(article, seconds: seconds) }
        }
        player.onFinished = { article, kind in
            guard kind == .full else { return }
            Task {
                await library.saveProgress(article, seconds: 0)
                await library.setRead(article, true)
            }
        }
    }
}
