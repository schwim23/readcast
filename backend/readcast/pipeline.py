"""The work done for each saved link: fetch, extract, summarize, speak.

Storage layout under DATA_DIR/articles/<id>/:
    source.html    the page as fetched (kept so extraction can be re-run)
    article.txt    the extracted article text
    summary.m4a    spoken summary (when a summary exists)
    full.m4a       the whole article, spoken
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import extract as ex
from .db import Database
from .summarize import Summarizer, SummaryError
from .textprep import speech_text, spoken_intro
from .tts import TTSEngine, TTSError, render

log = logging.getLogger(__name__)

AUDIO_KINDS = ("full", "summary")


@dataclass
class Deps:
    db: Database
    articles_dir: Path
    summarizer: Summarizer
    engine: TTSEngine
    fetcher: Callable[[str], ex.FetchedPage]
    max_article_chars: int = 400_000
    chunk_chars: int = 2000
    bitrate: str = "64k"


def article_dir(articles_dir: Path, article_id: str) -> Path:
    return articles_dir / article_id


def text_path(articles_dir: Path, article_id: str) -> Path:
    return article_dir(articles_dir, article_id) / "article.txt"


def audio_path(articles_dir: Path, article_id: str, kind: str) -> Path:
    if kind not in AUDIO_KINDS:
        raise ValueError(kind)
    return article_dir(articles_dir, article_id) / f"{kind}.m4a"


def remove_files(articles_dir: Path, article_id: str) -> None:
    folder = article_dir(articles_dir, article_id)
    if folder.is_dir() and folder.parent == articles_dir:
        shutil.rmtree(folder)


def process(row: dict, deps: Deps) -> None:
    """Run every stage for one article. Never raises; failures land in the row."""
    article_id = row["id"]
    db = deps.db
    folder = article_dir(deps.articles_dir, article_id)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        # 1. Fetch and extract.
        db.update(article_id, status="fetching", error=None)
        page = deps.fetcher(row["url"])
        (folder / "source.html").write_text(page.html, encoding="utf-8")
        art = ex.extract(page.html, page.url)
        text = art.text
        if len(text) > deps.max_article_chars:
            text = text[: deps.max_article_chars].rsplit(" ", 1)[0] + " …"
            log.info("article %s cut to %d characters", article_id, deps.max_article_chars)
        text_path(deps.articles_dir, article_id).write_text(text, encoding="utf-8")
        db.update(
            article_id,
            title=row.get("title") or art.title or page.url,
            author=art.author,
            site_name=art.site_name,
            published_at=art.published_at,
            word_count=len(text.split()),
        )
        row = db.get(article_id) or row

        # 2. Summarize. A failed summary doesn't stop the article.
        db.update(article_id, status="summarizing")
        summary, summary_error = None, None
        try:
            summary = deps.summarizer.summarize(title=row["title"], site=row["site_name"], text=text)
        except SummaryError as e:
            summary_error = str(e)
            log.warning("summary failed for %s: %s", article_id, e)
        db.update(article_id, summary=summary, summary_error=summary_error)

        # 3. Speak: summary first (short, so it's ready to play soonest), then the article.
        db.update(article_id, status="speaking")
        if summary:
            p = audio_path(deps.articles_dir, article_id, "summary")
            secs = render(deps.engine, speech_text(f"Summary of {row['title']}.\n\n{summary}"), p,
                          chunk_chars=deps.chunk_chars, bitrate=deps.bitrate)
            db.update(article_id, audio_summary_seconds=secs, audio_summary_bytes=p.stat().st_size)

        intro = spoken_intro(row["title"], row["author"], row["site_name"])
        p = audio_path(deps.articles_dir, article_id, "full")
        secs = render(deps.engine, speech_text(f"{intro}\n\n{text}"), p,
                      chunk_chars=deps.chunk_chars, bitrate=deps.bitrate)
        db.update(article_id, audio_full_seconds=secs, audio_full_bytes=p.stat().st_size,
                  status="ready", error=None)
        log.info("article %s ready (%.0fs of audio)", article_id, secs)
    except (ex.ExtractionError, TTSError) as e:
        db.update(article_id, status="failed", error=str(e))
        log.warning("article %s failed: %s", article_id, e)
    except Exception as e:  # noqa: BLE001 - keep the worker alive
        log.exception("article %s crashed", article_id)
        db.update(article_id, status="failed", error=f"Unexpected error: {e.__class__.__name__}")
