"""Download the speech model for the configured engine into the data volume, once.

    python -m readcast.voices ensure

Kokoro: kokoro-v1.0.onnx and voices-v1.0.bin (about 350 MB) from the kokoro-onnx
release, checked against pinned SHA-256 hashes. Piper: the configured voice (about 60 MB).
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import urllib.request
from pathlib import Path

from .config import get_settings

KOKORO_RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
KOKORO_FILES = {
    "kokoro-v1.0.onnx": "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def ensure_kokoro(voices_dir: Path) -> int:
    folder = voices_dir / "kokoro"
    folder.mkdir(parents=True, exist_ok=True)
    for name, digest in KOKORO_FILES.items():
        dest = folder / name
        if dest.exists():
            continue
        print(f"Downloading Kokoro {name} into {folder} ...", flush=True)
        partial = dest.with_suffix(dest.suffix + ".partial")
        with urllib.request.urlopen(KOKORO_RELEASE + name, timeout=60) as r, partial.open("wb") as f:
            while block := r.read(1 << 20):
                f.write(block)
        if _sha256(partial) != digest:
            partial.unlink()
            print(f"Checksum mismatch for {name}; not using it.", file=sys.stderr)
            return 1
        partial.replace(dest)
    print("Kokoro model present.")
    return 0


def ensure_piper(voices_dir: Path, voice: str) -> int:
    voices_dir.mkdir(parents=True, exist_ok=True)
    model = voices_dir / f"{voice}.onnx"
    if model.exists() and (voices_dir / f"{voice}.onnx.json").exists():
        print(f"Voice {voice} already present.")
        return 0
    print(f"Downloading Piper voice {voice} into {voices_dir} ...")
    return subprocess.call([sys.executable, "-m", "piper.download_voices", voice, "--data-dir", str(voices_dir)])


def ensure() -> int:
    s = get_settings()
    if s.tts_engine == "kokoro":
        return ensure_kokoro(s.voices_dir)
    if s.tts_engine == "piper":
        return ensure_piper(s.voices_dir, s.piper_voice)
    print(f"TTS engine is {s.tts_engine}; no local model needed.")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] != "ensure":
        print(__doc__)
        sys.exit(2)
    sys.exit(ensure())
