import SwiftUI

/// Mini player pinned to the bottom of the library and article screens.
struct PlayerBar: View {
    @Environment(AudioPlayer.self) private var player
    @State private var scrubbing: Double?

    var body: some View {
        if let article = player.article {
            VStack(spacing: 6) {
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(article.displayTitle).font(.subheadline.bold()).lineLimit(1)
                        Text(player.kind == .summary ? "Summary" : (player.isLocal ? "Article · offline" : "Article"))
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button { player.skip(-15) } label: { Image(systemName: "gobackward.15") }
                    Button { player.toggle() } label: {
                        Image(systemName: player.isPlaying ? "pause.fill" : "play.fill").font(.title2)
                    }
                    .frame(width: 36)
                    Button { player.skip(30) } label: { Image(systemName: "goforward.30") }
                    Menu {
                        ForEach(AudioPlayer.rates, id: \.self) { r in
                            Button(String(format: "%.1f×", r)) { player.rate = r }
                        }
                    } label: {
                        Text(String(format: "%.1f×", player.rate)).font(.caption.monospacedDigit())
                            .padding(.horizontal, 6).padding(.vertical, 3)
                            .background(.quaternary, in: Capsule())
                    }
                    Button { player.stop() } label: { Image(systemName: "xmark") }
                        .foregroundStyle(.secondary)
                }
                .buttonStyle(.plain)
                .imageScale(.large)

                Slider(
                    value: Binding(
                        get: { scrubbing ?? player.currentTime },
                        set: { scrubbing = $0 }
                    ),
                    in: 0...max(player.duration, 1),
                    onEditingChanged: { editing in
                        if !editing, let target = scrubbing {
                            player.seek(to: target)
                            scrubbing = nil
                        }
                    }
                )
                HStack {
                    Text((scrubbing ?? player.currentTime).clock)
                    Spacer()
                    Text("-" + max(0, player.duration - (scrubbing ?? player.currentTime)).clock)
                }
                .font(.caption2.monospacedDigit())
                .foregroundStyle(.secondary)
            }
            .padding(.horizontal)
            .padding(.vertical, 10)
            .background(.regularMaterial)
        }
    }
}
