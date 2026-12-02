import SwiftUI
import UIKit
import UniformTypeIdentifiers

/// Share sheet entry point: pulls the link out of what was shared, sends it to
/// the server, and closes. If the server can't be reached, the link waits in
/// the shared outbox and the app sends it on next launch.
final class ShareViewController: UIViewController {
    private let model = ShareModel()

    override func viewDidLoad() {
        super.viewDidLoad()
        let host = UIHostingController(rootView: ShareView(model: model) { [weak self] in self?.finish() })
        addChild(host)
        host.view.frame = view.bounds
        host.view.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        host.view.backgroundColor = .clear
        view.addSubview(host.view)
        host.didMove(toParent: self)

        Task { @MainActor in
            let items = extensionContext?.inputItems as? [NSExtensionItem] ?? []
            await model.run(items: items)
            try? await Task.sleep(for: .seconds(model.state == .saved ? 0.9 : 2.0))
            finish()
        }
    }

    private func finish() {
        extensionContext?.completeRequest(returningItems: nil)
    }
}

@MainActor
final class ShareModel: ObservableObject {
    enum State: Equatable { case working, saved, queued(String), failed(String) }
    @Published var state: State = .working
    @Published var title: String?

    func run(items: [NSExtensionItem]) async {
        guard let (url, title) = await Self.extractLink(from: items) else {
            state = .failed("No link found in what you shared.")
            return
        }
        self.title = title ?? url.host()
        guard let api = APIClient.shared else {
            Outbox.add(url: url, title: title)
            state = .queued("Open Readcast to finish setup; the link will be sent then.")
            return
        }
        do {
            _ = try await api.save(url: url, title: title, timeout: 12)
            state = .saved
        } catch {
            Outbox.add(url: url, title: title)
            state = .queued("Your server isn't reachable. Saved on the phone; it'll be sent when Readcast opens.")
        }
    }

    /// Safari and most apps share a URL; some share plain text with a link inside.
    static func extractLink(from items: [NSExtensionItem]) async -> (URL, String?)? {
        for item in items {
            let title = item.attributedContentText?.string.trimmingCharacters(in: .whitespacesAndNewlines)
            for provider in item.attachments ?? [] {
                if provider.hasItemConformingToTypeIdentifier(UTType.url.identifier),
                   let value = try? await provider.loadItem(forTypeIdentifier: UTType.url.identifier) {
                    if let url = value as? URL, !url.isFileURL { return (url, title.nilIfEmpty) }
                    if let data = value as? Data, let url = URL(dataRepresentation: data, relativeTo: nil) {
                        return (url, title.nilIfEmpty)
                    }
                }
                if provider.hasItemConformingToTypeIdentifier(UTType.plainText.identifier),
                   let value = try? await provider.loadItem(forTypeIdentifier: UTType.plainText.identifier),
                   let text = value as? String, let url = firstLink(in: text) {
                    return (url, title.nilIfEmpty)
                }
            }
            if let text = title, let url = firstLink(in: text) { return (url, nil) }
        }
        return nil
    }

    static func firstLink(in text: String) -> URL? {
        guard let detector = try? NSDataDetector(types: NSTextCheckingResult.CheckingType.link.rawValue) else { return nil }
        let range = NSRange(text.startIndex..., in: text)
        return detector.matches(in: text, range: range)
            .compactMap(\.url)
            .first { ["http", "https"].contains($0.scheme?.lowercased() ?? "") }
    }
}

private extension Optional where Wrapped == String {
    var nilIfEmpty: String? { (self?.isEmpty ?? true) ? nil : self }
}

struct ShareView: View {
    @ObservedObject var model: ShareModel
    var onClose: () -> Void

    var body: some View {
        VStack {
            Spacer()
            VStack(spacing: 12) {
                icon.font(.system(size: 40))
                Text(headline).font(.headline)
                if let title = model.title {
                    Text(title).font(.subheadline).foregroundStyle(.secondary).lineLimit(2)
                        .multilineTextAlignment(.center)
                }
                if let detail { Text(detail).font(.footnote).foregroundStyle(.secondary).multilineTextAlignment(.center) }
                Button("Done", action: onClose).buttonStyle(.bordered).padding(.top, 4)
            }
            .padding(24)
            .frame(maxWidth: 340)
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 20))
            Spacer()
        }
        .frame(maxWidth: .infinity)
        .background(Color.black.opacity(0.25))
    }

    @ViewBuilder private var icon: some View {
        switch model.state {
        case .working: ProgressView().controlSize(.large)
        case .saved: Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
        case .queued: Image(systemName: "tray.and.arrow.down.fill").foregroundStyle(.orange)
        case .failed: Image(systemName: "xmark.octagon.fill").foregroundStyle(.red)
        }
    }

    private var headline: String {
        switch model.state {
        case .working: "Saving to Readcast…"
        case .saved: "Saved. Summary and audio are on the way."
        case .queued: "Saved for later"
        case .failed: "Couldn't save"
        }
    }

    private var detail: String? {
        switch model.state {
        case let .queued(msg), let .failed(msg): msg
        default: nil
        }
    }
}
