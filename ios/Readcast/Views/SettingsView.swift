import SwiftUI

struct SettingsView: View {
    let isOnboarding: Bool
    var onDone: () -> Void

    @Environment(LibraryStore.self) private var library
    @Environment(DownloadManager.self) private var downloads

    @State private var server = AppConfig.serverURL?.absoluteString ?? ""
    @State private var token = AppConfig.token ?? ""
    @State private var testResult: String?
    @State private var testing = false
    @State private var confirmClear = false

    private var parsedURL: URL? {
        let trimmed = server.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: trimmed), let scheme = url.scheme, ["http", "https"].contains(scheme),
              url.host() != nil else { return nil }
        return url
    }

    private var canSave: Bool { parsedURL != nil && token.count >= 16 }

    var body: some View {
        Form {
            Section {
                TextField("https://your-server.your-tailnet.ts.net", text: $server)
                    .keyboardType(.URL)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                SecureField("API token", text: $token)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
            } header: {
                Text("Server")
            } footer: {
                Text("Use the HTTPS address that `tailscale serve` gives you, and the READCAST_API_TOKEN from the server's .env. Tailscale must be on to reach it away from home.")
            }

            Section {
                Button {
                    Task { await test() }
                } label: {
                    HStack {
                        Text("Test connection")
                        Spacer()
                        if testing { ProgressView() }
                    }
                }
                .disabled(!canSave || testing)
                if let testResult {
                    Text(testResult).font(.footnote).foregroundStyle(.secondary)
                }
            }

            if !isOnboarding {
                Section("Offline storage") {
                    LabeledContent("Downloaded",
                                   value: ByteCountFormatter.string(fromByteCount: downloads.totalBytes, countStyle: .file))
                    Button("Remove all downloads", role: .destructive) { confirmClear = true }
                }
            }
        }
        .navigationTitle(isOnboarding ? "Connect to your server" : "Settings")
        .toolbar {
            ToolbarItem(placement: .confirmationAction) {
                Button("Save") { save() }.disabled(!canSave)
            }
            if !isOnboarding {
                ToolbarItem(placement: .cancellationAction) { Button("Close") { onDone() } }
            }
        }
        .confirmationDialog("Remove all downloaded audio and text?", isPresented: $confirmClear,
                            titleVisibility: .visible) {
            Button("Remove all", role: .destructive) { downloads.removeAll() }
        }
    }

    private func test() async {
        guard let url = parsedURL else { return }
        testing = true
        defer { testing = false }
        let api = APIClient(config: ServerConfig(baseURL: url, token: token))
        do {
            let h = try await api.health()
            _ = try await api.list(limit: 1)  // proves the token works too
            testResult = "Connected. Server \(h.version), voice: \(h.ttsEngine), summaries: \(h.summarizer)."
        } catch {
            testResult = "Couldn't connect: \(error.localizedDescription)"
        }
    }

    private func save() {
        AppConfig.serverURL = parsedURL
        AppConfig.token = token.trimmingCharacters(in: .whitespacesAndNewlines)
        Task { await library.refresh() }
        onDone()
    }
}
