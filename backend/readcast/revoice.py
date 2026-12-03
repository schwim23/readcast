"""Re-record audio for saved articles with the current voice, from their stored text.

    python -m readcast.revoice --all          every ready article
    python -m readcast.revoice ID [ID ...]    just these

Use it after changing READCAST_TTS_ENGINE or the voice. Nothing is fetched or summarized
again, so it also works for articles whose page has gone away. In Docker:

    docker compose exec readcast python -m readcast.revoice --all
"""

from __future__ import annotations

import argparse
import logging
import sys

from .config import get_settings
from .main import build_deps
from .pipeline import speak, text_path
from .tts import TTSError


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m readcast.revoice", description=__doc__.splitlines()[0])
    ap.add_argument("ids", nargs="*", help="article ids")
    ap.add_argument("--all", action="store_true", help="every ready article")
    args = ap.parse_args(argv)
    if not args.ids and not args.all:
        ap.error("give article ids or --all")

    logging.basicConfig(level=logging.WARNING)
    deps = build_deps(get_settings())
    if args.all:
        rows, _ = deps.db.list(limit=100_000, offset=0, status="ready", unread=False)
    else:
        rows = [r for r in (deps.db.get(i) for i in args.ids) if r]
        missing = set(args.ids) - {r["id"] for r in rows}
        for i in sorted(missing):
            print(f"{i}: no such article", file=sys.stderr)

    failures = 0
    for row in rows:
        path = text_path(deps.articles_dir, row["id"])
        if row["status"] != "ready" or not path.exists():
            print(f"{row['id']}: skipped (status {row['status']}, text {'present' if path.exists() else 'missing'})")
            continue
        try:
            secs = speak(row, path.read_text(encoding="utf-8"), row.get("summary"), deps)
        except TTSError as e:
            failures += 1
            print(f"{row['id']}: failed: {e}", file=sys.stderr)
            continue
        print(f"{row['id']}: {secs:.0f}s  {row.get('title') or ''}", flush=True)
    print(f"Done with {deps.engine.name}: {len(rows) - failures} of {len(rows)} articles.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
