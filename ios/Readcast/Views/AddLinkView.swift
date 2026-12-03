import SwiftUI
import UIKit

/// Save a link or paste text by hand (the share sheet is the usual way in).
struct AddLinkView: View {
    enum Mode: String, CaseIterable { case link = "Link", text = "Text" }

    @Environment(LibraryStore.self) private var library
    @Environment(\.dismiss) private var dismiss
    @State private var mode: Mode = .link
    @State private var link = ""
    @State private var noteTitle = ""
    @State private var note = ""
    @State private var saving = false

    private var url: URL? {
        let trimmed = link.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let u = URL(string: trimmed), ["http", "https"].contains(u.scheme ?? ""), u.host() != nil else { return nil }
        return u
    }

    private var noteText: String { note.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var canSave: Bool { !saving && (mode == .link ? url != nil : noteText.split(separator: " ").count >= 5) }

    var body: some View {
        NavigationStack {
            Form {
                Picker("Save", selection: $mode) {
                    ForEach(Mode.allCases, id: \.self) { Text($0.rawValue) }
                }
                .pickerStyle(.segmented)
                .listRowBackground(Color.clear)

                switch mode {
                case .link:
                    TextField("https://…", text: $link, axis: .vertical)
                        .keyboardType(.URL)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    Button("Paste from clipboard") {
                        if let s = UIPasteboard.general.url?.absoluteString ?? UIPasteboard.general.string { link = s }
                    }
                case .text:
                    TextField("Title (optional)", text: $noteTitle)
                    TextEditor(text: $note)
                        .frame(minHeight: 160)
                        .overlay(alignment: .topLeading) {
                            if note.isEmpty {
                                Text("Paste a newsletter, a note, anything to listen to…")
                                    .foregroundStyle(.tertiary).padding(.top, 8).padding(.leading, 4)
                                    .allowsHitTesting(false)
                            }
                        }
                    Button("Paste from clipboard") {
                        if let s = UIPasteboard.general.string { note = s }
                    }
                }
            }
            .navigationTitle(mode == .link ? "Save a link" : "Save text")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        saving = true
                        Task {
                            if mode == .link, let url {
                                _ = await library.save(url)
                            } else {
                                let title = noteTitle.trimmingCharacters(in: .whitespacesAndNewlines)
                                _ = await library.saveText(noteText, title: title.isEmpty ? nil : title)
                            }
                            dismiss()
                        }
                    }
                    .disabled(!canSave)
                }
            }
        }
        .presentationDetents(mode == .link ? [.medium] : [.large])
    }
}
