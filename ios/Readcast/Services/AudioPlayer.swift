import AVFoundation
import MediaPlayer
import Observation

/// One shared player: background audio, lock-screen controls, speed, and
/// resume where you left off (progress is saved to the server for the article audio).
@MainActor
@Observable
final class AudioPlayer {
    private(set) var article: Article?
    private(set) var kind: AudioKind = .full
    private(set) var isPlaying = false
    private(set) var currentTime: Double = 0
    private(set) var duration: Double = 0
    private(set) var isLocal = false
    var rate: Float = 1.0 {
        didSet {
            UserDefaults.standard.set(rate, forKey: "playbackRate")
            if isPlaying { player.rate = rate }
            updateNowPlaying()
        }
    }

    static let rates: [Float] = [0.8, 1.0, 1.2, 1.4, 1.6, 1.8, 2.0]

    @ObservationIgnored private let player = AVPlayer()
    @ObservationIgnored private var timeObserver: Any?
    @ObservationIgnored private var endObserver: NSObjectProtocol?
    @ObservationIgnored private var lastSavedProgress: Double = 0
    @ObservationIgnored var onFinished: ((Article, AudioKind) -> Void)?
    @ObservationIgnored var onProgress: ((Article, Double) -> Void)?

    init() {
        let saved = UserDefaults.standard.float(forKey: "playbackRate")
        rate = saved > 0 ? saved : 1.0
        player.automaticallyWaitsToMinimizeStalling = true
        configureSession()
        configureRemoteCommands()
        timeObserver = player.addPeriodicTimeObserver(forInterval: CMTime(seconds: 0.5, preferredTimescale: 600),
                                                      queue: .main) { [weak self] time in
            MainActor.assumeIsolated { self?.tick(time.seconds) }
        }
    }

    // MARK: playback

    /// Plays the downloaded file when there is one, otherwise streams from the server.
    func play(_ article: Article, kind: AudioKind, localURL: URL?, api: APIClient?) {
        if self.article?.id == article.id, self.kind == kind, player.currentItem != nil {
            resume()
            return
        }
        let asset: AVURLAsset
        if let localURL {
            asset = AVURLAsset(url: localURL)
            isLocal = true
        } else if let api, let req = try? api.audioRequest(article.id, kind: kind), let url = req.url {
            // AVPlayer can't take a URLRequest; this options key passes the auth header.
            asset = AVURLAsset(url: url, options: ["AVURLAssetHTTPHeaderFieldsKey": req.allHTTPHeaderFields ?? [:]])
            isLocal = false
        } else {
            return
        }
        self.article = article
        self.kind = kind
        duration = article.audio(kind)?.seconds ?? 0
        currentTime = 0
        let item = AVPlayerItem(asset: asset)
        item.audioTimePitchAlgorithm = .timeDomain  // keeps voices natural at higher speeds
        player.replaceCurrentItem(with: item)

        if let endObserver { NotificationCenter.default.removeObserver(endObserver) }
        endObserver = NotificationCenter.default.addObserver(
            forName: .AVPlayerItemDidPlayToEndTime, object: item, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.finished() }
        }

        // Pick up where you left off in the full article (unless you were at the very end).
        let start = kind == .full ? article.progressSeconds : 0
        if start > 5, start < duration - 10 {
            player.seek(to: CMTime(seconds: start, preferredTimescale: 600))
            currentTime = start
        }
        lastSavedProgress = start
        try? AVAudioSession.sharedInstance().setActive(true)
        player.playImmediately(atRate: rate)
        isPlaying = true
        updateNowPlaying()
    }

    func resume() {
        guard player.currentItem != nil else { return }
        player.playImmediately(atRate: rate)
        isPlaying = true
        updateNowPlaying()
    }

    func pause() {
        player.pause()
        isPlaying = false
        saveProgress(force: true)
        updateNowPlaying()
    }

    func toggle() { isPlaying ? pause() : resume() }

    func skip(_ seconds: Double) { seek(to: currentTime + seconds) }

    func seek(to seconds: Double) {
        let target = max(0, min(seconds, duration > 0 ? duration - 0.5 : seconds))
        player.seek(to: CMTime(seconds: target, preferredTimescale: 600))
        currentTime = target
        updateNowPlaying()
    }

    func stop() {
        saveProgress(force: true)
        player.pause()
        player.replaceCurrentItem(with: nil)
        article = nil
        isPlaying = false
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
    }

    // MARK: internals

    private func tick(_ seconds: Double) {
        guard seconds.isFinite else { return }
        currentTime = seconds
        if let d = player.currentItem?.duration.seconds, d.isFinite, d > 0 { duration = d }
        saveProgress(force: false)
    }

    private func saveProgress(force: Bool) {
        guard let article, kind == .full else { return }
        if force || abs(currentTime - lastSavedProgress) >= 15 {
            lastSavedProgress = currentTime
            onProgress?(article, currentTime)
        }
    }

    private func finished() {
        isPlaying = false
        if let article { onFinished?(article, kind) }
        updateNowPlaying()
    }

    private func configureSession() {
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .spokenAudio, policy: .longFormAudio)
    }

    private func configureRemoteCommands() {
        // Remote commands arrive on the main thread.
        let c = MPRemoteCommandCenter.shared()
        c.playCommand.addTarget { [weak self] _ in
            MainActor.assumeIsolated { self?.resume() }
            return .success
        }
        c.pauseCommand.addTarget { [weak self] _ in
            MainActor.assumeIsolated { self?.pause() }
            return .success
        }
        c.togglePlayPauseCommand.addTarget { [weak self] _ in
            MainActor.assumeIsolated { self?.toggle() }
            return .success
        }
        c.skipForwardCommand.preferredIntervals = [30]
        c.skipForwardCommand.addTarget { [weak self] _ in
            MainActor.assumeIsolated { self?.skip(30) }
            return .success
        }
        c.skipBackwardCommand.preferredIntervals = [15]
        c.skipBackwardCommand.addTarget { [weak self] _ in
            MainActor.assumeIsolated { self?.skip(-15) }
            return .success
        }
        c.changePlaybackPositionCommand.addTarget { [weak self] event in
            guard let e = event as? MPChangePlaybackPositionCommandEvent else { return .commandFailed }
            let position = e.positionTime
            MainActor.assumeIsolated { self?.seek(to: position) }
            return .success
        }
    }

    private func updateNowPlaying() {
        guard let article else { return }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = [
            MPMediaItemPropertyTitle: kind == .summary ? "Summary: \(article.displayTitle)" : article.displayTitle,
            MPMediaItemPropertyArtist: article.siteName ?? article.host ?? "Readcast",
            MPMediaItemPropertyAlbumTitle: "Readcast",
            MPMediaItemPropertyPlaybackDuration: duration,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: currentTime,
            MPNowPlayingInfoPropertyPlaybackRate: isPlaying ? Double(rate) : 0,
            MPNowPlayingInfoPropertyDefaultPlaybackRate: Double(rate),
        ]
    }
}
