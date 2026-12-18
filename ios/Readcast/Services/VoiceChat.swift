import AVFoundation
import Observation
import Speech

/// Hands-free talk about an article: listen (on-device speech recognition when the phone
/// supports it), send the question, speak the answer with the server's voice sentence by
/// sentence, then listen again. Tapping the mic while it talks interrupts it.
@MainActor
@Observable
final class VoiceChat {
    enum Phase: Equatable { case idle, listening, thinking, speaking }

    private(set) var phase: Phase = .idle
    private(set) var transcript = ""
    private(set) var isConversationOn = false  // keep listening after each answer
    var errorMessage: String?
    var readAnswersAloud: Bool = UserDefaults.standard.bool(forKey: "readAnswersAloud") {
        didSet { UserDefaults.standard.set(readAnswersAloud, forKey: "readAnswersAloud") }
    }

    /// Set by the view: sends the recognized question.
    @ObservationIgnored var onQuestion: ((String) -> Void)?

    @ObservationIgnored private let recognizer = SFSpeechRecognizer()
    @ObservationIgnored private let engine = AVAudioEngine()
    @ObservationIgnored private var request: SFSpeechAudioBufferRecognitionRequest?
    @ObservationIgnored private var task: SFSpeechRecognitionTask?
    @ObservationIgnored private var silenceTimer: Timer?
    @ObservationIgnored private let speaker = ReplySpeaker()

    init() {
        speaker.onIdle = { [weak self] in self?.answerFinishedSpeaking() }
    }

    var speaksAnswers: Bool { readAnswersAloud || isConversationOn }

    // MARK: control

    func toggleConversation(pausing player: AudioPlayer) {
        if isConversationOn { endConversation() } else {
            isConversationOn = true
            player.pause()
            Task { await listen() }
        }
    }

    /// Mic button: ask one question by voice, or interrupt the spoken answer.
    func tapMic(pausing player: AudioPlayer) {
        if phase == .speaking { speaker.stop(); phase = .idle }
        if phase == .listening { finishListening(send: true); return }
        player.pause()
        Task { await listen() }
    }

    func endConversation() {
        isConversationOn = false
        speaker.stop()
        stopRecognition()
        phase = .idle
        restorePlaybackSession()
    }

    // MARK: answers

    /// Feed streamed answer text; nil marks the end of the answer.
    func answerText(_ piece: String?, api: APIClient?) {
        guard speaksAnswers, let api else {
            if piece == nil, phase == .thinking { answerFinishedSpeaking() }
            return
        }
        if let piece {
            if phase == .thinking { phase = .speaking }
            speaker.feed(piece, api: api)
        } else {
            speaker.finish(api: api)
        }
    }

    func questionSent() {
        if phase != .speaking { phase = .thinking }
    }

    private func answerFinishedSpeaking() {
        phase = .idle
        if isConversationOn {
            Task { await listen() }
        } else {
            restorePlaybackSession()
        }
    }

    // MARK: listening

    private func listen() async {
        guard phase != .listening else { return }
        guard await authorize() else {
            errorMessage = "Allow Microphone and Speech Recognition for Readcast in Settings to talk to it."
            isConversationOn = false
            return
        }
        guard let recognizer, recognizer.isAvailable else {
            errorMessage = "Speech recognition isn't available right now."
            isConversationOn = false
            return
        }
        speaker.stop()
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playAndRecord, mode: .default,
                                    options: [.defaultToSpeaker, .allowBluetoothHFP, .duckOthers])
            try session.setActive(true)

            let request = SFSpeechAudioBufferRecognitionRequest()
            request.shouldReportPartialResults = true
            if recognizer.supportsOnDeviceRecognition { request.requiresOnDeviceRecognition = true }
            self.request = request
            transcript = ""

            let input = engine.inputNode
            let format = input.outputFormat(forBus: 0)
            input.removeTap(onBus: 0)
            input.installTap(onBus: 0, bufferSize: 1024, format: format) { [weak request] buffer, _ in
                request?.append(buffer)
            }
            engine.prepare()
            try engine.start()
            phase = .listening

            task = recognizer.recognitionTask(with: request) { [weak self] result, error in
                let text = result?.bestTranscription.formattedString
                let final = result?.isFinal ?? false
                Task { @MainActor in
                    guard let self, self.phase == .listening else { return }
                    if let text {
                        self.transcript = text
                        self.armSilenceTimer()
                    }
                    if final || error != nil { self.finishListening(send: true) }
                }
            }
            armSilenceTimer(initial: true)
        } catch {
            errorMessage = "Couldn't start the microphone."
            stopRecognition()
            phase = .idle
        }
    }

    /// Ends the question after a pause in speech (or long silence before any).
    private func armSilenceTimer(initial: Bool = false) {
        silenceTimer?.invalidate()
        silenceTimer = Timer.scheduledTimer(withTimeInterval: initial ? 8 : 1.6, repeats: false) { [weak self] _ in
            Task { @MainActor in self?.finishListening(send: true) }
        }
    }

    private func finishListening(send: Bool) {
        guard phase == .listening else { return }
        let question = transcript.trimmingCharacters(in: .whitespacesAndNewlines)
        stopRecognition()
        phase = .idle
        if send, !question.isEmpty {
            onQuestion?(question)
        } else if isConversationOn {
            endConversation()  // nothing heard: stop rather than listen forever
        } else {
            restorePlaybackSession()
        }
    }

    private func stopRecognition() {
        silenceTimer?.invalidate()
        silenceTimer = nil
        if engine.isRunning { engine.stop() }
        engine.inputNode.removeTap(onBus: 0)
        request?.endAudio()
        task?.cancel()
        request = nil
        task = nil
    }

    private func authorize() async -> Bool {
        let speech = await withCheckedContinuation { cont in
            SFSpeechRecognizer.requestAuthorization { cont.resume(returning: $0 == .authorized) }
        }
        guard speech else { return false }
        return await AVAudioApplication.requestRecordPermission()
    }

    /// Back to the article player's settings (background playback, lock screen).
    private func restorePlaybackSession() {
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .spokenAudio, policy: .longFormAudio)
    }
}

/// Speaks streamed answer text with the server's voice: splits it into sentences, fetches
/// each one's audio while the previous one plays, and plays them in order.
@MainActor
final class ReplySpeaker: NSObject, AVAudioPlayerDelegate {
    var onIdle: (() -> Void)?

    private var buffer = ""
    private var queue: [Task<Data?, Never>] = []
    private var player: AVAudioPlayer?
    private var isBusy = false     // a clip is loading or playing
    private var finished = false   // the whole answer has been fed
    private var generation = 0     // bumped by stop() so late clips are dropped

    func feed(_ text: String, api: APIClient) {
        finished = false
        buffer += text
        while let range = buffer.range(of: #"[.!?]["')\]]*\s+"#, options: .regularExpression) {
            let sentence = String(buffer[..<range.upperBound])
            buffer.removeSubrange(..<range.upperBound)
            enqueue(sentence, api: api)
        }
    }

    func finish(api: APIClient) {
        if !buffer.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { enqueue(buffer, api: api) }
        buffer = ""
        finished = true
        if !isBusy, queue.isEmpty { finished = false; onIdle?() }
    }

    func stop() {
        generation += 1
        queue.forEach { $0.cancel() }
        queue = []
        buffer = ""
        finished = false
        isBusy = false
        player?.stop()
        player = nil
    }

    private func enqueue(_ sentence: String, api: APIClient) {
        let clean = sentence.replacingOccurrences(of: "**", with: "")
            .replacingOccurrences(of: #"(?m)^\s*[-*•]\s+"#, with: "", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        queue.append(Task { try? await api.speak(clean) })
        if !isBusy { playNext() }
    }

    private func playNext() {
        player = nil
        guard !queue.isEmpty else {
            isBusy = false
            if finished { finished = false; onIdle?() }
            return
        }
        isBusy = true
        let next = queue.removeFirst()
        let gen = generation
        Task {
            let data = await next.value
            guard gen == self.generation else { return }
            if let data, let p = try? AVAudioPlayer(data: data) {
                p.delegate = self
                self.player = p
                if !p.play() { self.playNext() }
            } else {
                self.playNext()  // skip a sentence that failed to synthesize
            }
        }
    }

    nonisolated func audioPlayerDidFinishPlaying(_ player: AVAudioPlayer, successfully flag: Bool) {
        Task { @MainActor in
            guard player === self.player else { return }
            self.playNext()
        }
    }
}
