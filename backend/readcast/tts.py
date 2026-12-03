"""Text to speech engines and audio assembly.

Kokoro (default) is an open 82M-parameter model that runs fully on the server and
sounds natural. Piper is the older, lighter local engine (more robotic). Edge
(optional) uses Microsoft's free neural voices but sends the text to Microsoft,
so it is opt-in.

Every engine writes one audio file per chunk; ffmpeg joins the chunks into a
single mono AAC .m4a, which iOS plays and streams natively.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import tempfile
import threading
import wave
from pathlib import Path
from typing import Protocol

from .textprep import chunk_text

log = logging.getLogger(__name__)


class TTSError(RuntimeError):
    pass


class TTSEngine(Protocol):
    name: str
    ext: str  # extension of the per-chunk files this engine writes

    def synthesize_chunk(self, text: str, out_path: Path) -> None: ...


class PiperEngine:
    name = "piper"
    ext = "wav"

    def __init__(self, voice: str, voices_dir: Path, length_scale: float = 1.0):
        self.voice_name = voice
        self.voices_dir = voices_dir
        self.length_scale = length_scale
        self._voice = None

    @property
    def model_path(self) -> Path:
        return self.voices_dir / f"{self.voice_name}.onnx"

    def _load(self):
        if self._voice is None:
            from piper import PiperVoice  # imported lazily: heavy

            if not self.model_path.exists():
                raise TTSError(
                    f"Piper voice {self.voice_name} isn't downloaded. Run: "
                    f"python -m readcast.voices ensure"
                )
            self._voice = PiperVoice.load(self.model_path)
        return self._voice

    def synthesize_chunk(self, text: str, out_path: Path) -> None:
        from piper.config import SynthesisConfig

        voice = self._load()
        cfg = SynthesisConfig(length_scale=self.length_scale)
        with wave.open(str(out_path), "wb") as wav:
            voice.synthesize_wav(text, wav, syn_config=cfg)


class KokoroEngine:
    """Kokoro v1.0 through kokoro-onnx (onnxruntime on CPU). 24 kHz mono."""

    name = "kokoro"
    ext = "wav"
    MODEL = "kokoro-v1.0.onnx"
    VOICES = "voices-v1.0.bin"

    def __init__(self, voice: str, voices_dir: Path, speed: float = 1.0, lang: str = "en-us"):
        self.voice = voice
        self.dir = voices_dir / "kokoro"
        self.speed = speed
        self.lang = lang
        self._kokoro = None
        self._lock = threading.Lock()  # the worker and voice chat may both speak

    def _load(self):
        if self._kokoro is None:
            from kokoro_onnx import Kokoro  # imported lazily: heavy

            model, voices = self.dir / self.MODEL, self.dir / self.VOICES
            if not (model.exists() and voices.exists()):
                raise TTSError("The Kokoro model isn't downloaded. Run: python -m readcast.voices ensure")
            self._kokoro = Kokoro(str(model), str(voices))
            if self.voice not in self._kokoro.get_voices():
                raise TTSError(f"Kokoro has no voice named {self.voice!r}.")
        return self._kokoro

    def synthesize_chunk(self, text: str, out_path: Path) -> None:
        import numpy as np

        with self._lock:
            kokoro = self._load()
            try:
                samples, rate = kokoro.create(text, voice=self.voice, speed=self.speed, lang=self.lang)
            except Exception as e:  # noqa: BLE001 - normalize
                raise TTSError(f"Kokoro failed: {e.__class__.__name__}") from e
        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
        with wave.open(str(out_path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm)


class EdgeEngine:
    name = "edge"
    ext = "mp3"

    def __init__(self, voice: str):
        self.voice = voice

    def synthesize_chunk(self, text: str, out_path: Path) -> None:
        import edge_tts

        async def run() -> bytes:
            audio = bytearray()
            async for part in edge_tts.Communicate(text, self.voice).stream():
                if part["type"] == "audio":
                    audio.extend(part["data"])
            return bytes(audio)

        try:
            data = asyncio.run(run())
        except Exception as e:  # noqa: BLE001 - normalize
            raise TTSError(f"edge-tts failed: {e.__class__.__name__}") from e
        if not data:
            raise TTSError("edge-tts returned no audio.")
        out_path.write_bytes(data)


def build_engine(settings) -> TTSEngine:
    if settings.tts_engine == "edge":
        return EdgeEngine(settings.edge_voice)
    if settings.tts_engine == "kokoro":
        return KokoroEngine(settings.kokoro_voice, settings.voices_dir, settings.kokoro_speed)
    return PiperEngine(settings.piper_voice, settings.voices_dir, settings.piper_length_scale)


def _need(binary: str) -> str:
    path = shutil.which(binary)
    if not path:
        raise TTSError(f"{binary} is not installed.")
    return path


def render(
    engine: TTSEngine,
    text: str,
    out_path: Path,
    *,
    chunk_chars: int = 2000,
    bitrate: str = "64k",
) -> float:
    """Speak `text` into `out_path` (.m4a). Returns the duration in seconds."""
    chunks = chunk_text(text, chunk_chars)
    if not chunks:
        raise TTSError("Nothing to speak.")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="readcast-tts-") as tmp:
        tmpdir = Path(tmp)
        files: list[Path] = []
        for i, chunk in enumerate(chunks):
            f = tmpdir / f"chunk-{i:04d}.{engine.ext}"
            engine.synthesize_chunk(chunk, f)
            files.append(f)
        listing = tmpdir / "list.txt"
        listing.write_text("".join(f"file '{f.name}'\n" for f in files))
        partial = out_path.with_suffix(".partial.m4a")
        cmd = [
            _need("ffmpeg"), "-y", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(listing),
            "-ac", "1", "-c:a", "aac", "-b:a", bitrate, "-movflags", "+faststart",
            str(partial),
        ]
        proc = subprocess.run(cmd, cwd=tmpdir, capture_output=True, text=True)
        if proc.returncode != 0:
            raise TTSError(f"ffmpeg failed: {proc.stderr.strip()[:300]}")
        partial.replace(out_path)  # atomic: clients never see half a file
    return probe_duration(out_path)


def probe_duration(path: Path) -> float:
    proc = subprocess.run(
        [_need("ffprobe"), "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True,
    )
    try:
        return round(float(proc.stdout.strip()), 2)
    except ValueError as e:
        raise TTSError("Couldn't read the audio duration.") from e
