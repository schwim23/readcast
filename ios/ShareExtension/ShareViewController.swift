import SwiftUI
import UIKit
import UniformTypeIdentifiers

/// Share sheet entry point: takes what was shared (from Safari, the page as you see it;
/// otherwise a link, or plain text), sends it to the server, and closes. If the server
/// can't be reached, it waits in the shared outbox and the app sends it on next launch.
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
        guard let shared = await Self.extract(from: items) else {
            state = .failed("Nothing to save in what you shared.")
            return
        }
        self.title = shared.title ?? shared.url?.host() ?? shared.text.map { String($0.prefix(80)) }
        guard let api = APIClient.shared else {
            Outbox.add(url: shared.url, title: shared.title, html: shared.html, text: shared.text)
            state = .queued("Open Readcast to finish setup; it will be sent then.")
            return
        }
        do {
            // A captured page can be a few MB, so give it longer than a bare link.
            _ = try await api.save(url: shared.url, title: shared.title, html: shared.html, text: shared.text,
                                   timeout: shared.html == nil ? 12 : 30)
            state = .saved
        } catch {
            Outbox.add(url: shared.url, title: shared.title, html: shared.html, text: shared.text)
            state = .queued("Your server isn't reachable. Saved on the phone; it'll be sent when Readcast opens.")
        }
    }

    struct Shared {
        var url: URL?
        var title: String?
        var html: String?   // the page as Safari rendered it (signed in to your subscriptions)
        var text: String?   // shared text with no link in it
    }

    /// In order of preference: the page Safari captured (ReadcastPreprocess.js), a URL,
    /// text containing a link, then plain text saved as a note.
    static func extract(from items: [NSExtensionItem]) async -> Shared? {
        var fallback: Shared?
        for item in items {
            let title = item.attributedContentText?.string.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
            for provider in item.attachments ?? [] {
                if provider.hasItemConformingToTypeIdentifier(UTType.propertyList.identifier),
                   let dict = try? await provider.loadItem(forTypeIdentifier: UTType.propertyList.identifier) as? NSDictionary,
                   let page = dict[NSExtensionJavaScriptPreprocessingResultsKey] as? [String: Any],
                   let urlString = page["url"] as? String, let url = URL(string: urlString),
                   ["http", "https"].contains(url.scheme?.lowercased() ?? "") {
                    let html = (page["html"] as? String).flatMap { $0.isEmpty ? nil : $0 }
                    let pageTitle = (page["title"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines).nilIfEmpty
                    return Shared(url: url, title: pageTitle ?? title, html: html)
                }
                if provider.hasItemConformingToTypeIdentifier(UTType.url.identifier),
                   let value = try? await provider.loadItem(forTypeIdentifier: UTType.url.identifier) {
                    if let url = value as? URL, !url.isFileURL { return Shared(url: url, title: title) }
                    if let data = value as? Data, let url = URL(dataRepresentation: data, relativeTo: nil) {
                        return Shared(url: url, title: title)
                    }
                }
                if provider.hasItemConformingToTypeIdentifier(UTType.plainText.identifier),
                   let value = try? await provider.loadItem(forTypeIdentifier: UTType.plainText.identifier),
                   let text = value as? String {
                    if let url = firstLink(in: text), text.count < 400 { return Shared(url: url, title: title) }
                    let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !trimmed.isEmpty, fallback == nil { fallback = Shared(title: title, text: trimmed) }
                }
            }
            if let text = title, let url = firstLink(in: text) { return Shared(url: url) }
            if fallback == nil, let text = title, text.count > 40 { fallback = Shared(text: text) }
        }
        return fallback
    }

    static func firstLink(in text: String) -> URL? {
        guard let detector = try? NSDataDetector(types: NSTextCheckingResult.CheckingType.link.rawValue) else { return nil }
        let range = NSRange(text.startIndex..., in: text)
        return detector.matches(in: text, range: range)
            .compactMap(\.url)
            .first { ["http", "https"].contains($0.scheme?.lowercased() ?? "") }
    }
}

private extension String {
    var nilIfEmpty: String? { isEmpty ? nil : self }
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
