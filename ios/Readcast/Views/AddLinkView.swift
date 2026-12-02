import SwiftUI
import UIKit

/// Save a link by hand (the share sheet is the usual way in).
struct AddLinkView: View {
    @Environment(LibraryStore.self) private var library
    @Environment(\.dismiss) private var dismiss
    @State private var text = ""
    @State private var saving = false

    private var url: URL? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let u = URL(string: trimmed), ["http", "https"].contains(u.scheme ?? ""), u.host() != nil else { return nil }
        return u
    }

    var body: some View {
        NavigationStack {
            Form {
                TextField("https://…", text: $text, axis: .vertical)
                    .keyboardType(.URL)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                Button("Paste from clipboard") {
                    if let s = UIPasteboard.general.url?.absoluteString ?? UIPasteboard.general.string { text = s }
                }
            }
            .navigationTitle("Save a link")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        guard let url else { return }
                        saving = true
                        Task {
                            _ = await library.save(url)
                            dismiss()
                        }
                    }
                    .disabled(url == nil || saving)
                }
            }
        }
        .presentationDetents([.medium])
    }
}
