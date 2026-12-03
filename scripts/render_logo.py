"""Render the Readcast logo SVGs into the PNG/ICO files the app, web, extension and README use.

Usage (from the repo root):
    pip install cairosvg pillow
    python scripts/render_logo.py
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import cairosvg
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
LOGO = ROOT / "assets" / "logo"
APPICON = ROOT / "ios" / "Readcast" / "Assets.xcassets" / "AppIcon.appiconset"
STATIC = ROOT / "backend" / "readcast" / "static"
EXTENSION = ROOT / "chrome-extension" / "icons"


def png(svg: Path, size: int) -> bytes:
    return cairosvg.svg2png(url=str(svg), output_width=size, output_height=size)


def save(data: bytes, path: Path, *, opaque: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.open(io.BytesIO(data))
    if opaque:  # App Store icons must have no alpha channel.
        img = img.convert("RGB")
    img.save(path, optimize=True)


def main() -> None:
    icon, logo, fav = LOGO / "readcast-icon.svg", LOGO / "readcast-logo.svg", LOGO / "favicon.svg"

    save(png(icon, 1024), APPICON / "AppIcon-1024.png", opaque=True)
    (APPICON / "Contents.json").write_text(json.dumps({
        "images": [{"filename": "AppIcon-1024.png", "idiom": "universal",
                    "platform": "ios", "size": "1024x1024"}],
        "info": {"author": "xcode", "version": 1},
    }, indent=2) + "\n")

    save(png(logo, 512), LOGO / "readcast-logo-512.png")
    save(png(logo, 180), STATIC / "apple-touch-icon.png")
    save(png(fav, 32), STATIC / "favicon-32.png")
    (STATIC / "favicon.svg").write_bytes(fav.read_bytes())

    # Chrome extension: the small sizes use the simplified favicon, like the browser tab.
    for size in (16, 32):
        save(png(fav, size), EXTENSION / f"icon-{size}.png")
    for size in (48, 128):
        save(png(icon, size), EXTENSION / f"icon-{size}.png")

    frames = [Image.open(io.BytesIO(png(fav, s))).convert("RGBA") for s in (16, 32, 48)]
    frames[-1].save(STATIC / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    print("rendered logo files")


if __name__ == "__main__":
    main()
