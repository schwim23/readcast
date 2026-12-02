"""Download the Piper voice into the data volume if it isn't there yet.

    python -m readcast.voices ensure
"""

from __future__ import annotations

import subprocess
import sys

from .config import get_settings


def ensure() -> int:
    s = get_settings()
    if s.tts_engine != "piper":
        print(f"TTS engine is {s.tts_engine}; no Piper voice needed.")
        return 0
    s.voices_dir.mkdir(parents=True, exist_ok=True)
    model = s.voices_dir / f"{s.piper_voice}.onnx"
    if model.exists() and (s.voices_dir / f"{s.piper_voice}.onnx.json").exists():
        print(f"Voice {s.piper_voice} already present.")
        return 0
    print(f"Downloading Piper voice {s.piper_voice} into {s.voices_dir} ...")
    return subprocess.call(
        [sys.executable, "-m", "piper.download_voices", s.piper_voice, "--data-dir", str(s.voices_dir)]
    )


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] != "ensure":
        print(__doc__)
        sys.exit(2)
    sys.exit(ensure())
