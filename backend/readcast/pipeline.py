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
from typing import Any, Callable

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
    chatter: Any = None  # chat.Chatter; None means discussion is off
    speech_engine: TTSEngine | None = None  # speaks chat replies; separate so articles don't block it


def article_dir(articles_dir: Path, article_id: str) -> Path:
    return articles_dir / article_id


def text_path(articles_dir: Path, article_id: str) -> Path:
    return article_dir(articles_dir, article_id) / "article.txt"


# What the phone sent instead of a link to fetch: the page as Safari rendered it, or plain
# text. Kept so Retry re-extracts it rather than fetching a paywalled page signed out.
CAPTURED_HTML = "captured.html"
CAPTURED_TEXT = "captured.txt"


def save_captured(articles_dir: Path, article_id: str, *, html: str | None = None, text: str | None = None) -> None:
    folder = article_dir(articles_dir, article_id)
    folder.mkdir(parents=True, exist_ok=True)
    for name in (CAPTURED_HTML, CAPTURED_TEXT):
        (folder / name).unlink(missing_ok=True)
    name, body = (CAPTURED_HTML, html) if html is not None else (CAPTURED_TEXT, text or "")
    tmp = folder / (name + ".partial")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(folder / name)


def first_line_title(text: str) -> str:
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "Untitled note")
    return line if len(line) <= 90 else line[:87].rsplit(" ", 1)[0] + "…"


def audio_path(articles_dir: Path, article_id: str, kind: str) -> Path:
    if kind not in AUDIO_KINDS:
        raise ValueError(kind)
    return article_dir(articles_dir, article_id) / f"{kind}.m4a"


def remove_files(articles_dir: Path, article_id: str) -> None:
    folder = article_dir(articles_dir, article_id)
    if folder.is_dir() and folder.parent == articles_dir:
        shutil.rmtree(folder)


def speak(row: dict, text: str, summary: str | None, deps: Deps) -> float:
    """Record the summary first (short, so it's playable soonest), then the article.
    Returns the full article's duration. Also used by `python -m readcast.revoice`."""
    article_id, db = row["id"], deps.db
    if summary:
        p = audio_path(deps.articles_dir, article_id, "summary")
        secs = render(deps.engine, speech_text(f"Summary of {row['title']}.\n\n{summary}"), p,
                      chunk_chars=deps.chunk_chars, bitrate=deps.bitrate)
        db.update(article_id, audio_summary_seconds=secs, audio_summary_bytes=p.stat().st_size)

    intro = spoken_intro(row["title"], row["author"], row["site_name"])
    p = audio_path(deps.articles_dir, article_id, "full")
    secs = render(deps.engine, speech_text(f"{intro}\n\n{text}"), p,
                  chunk_chars=deps.chunk_chars, bitrate=deps.bitrate)
    db.update(article_id, audio_full_seconds=secs, audio_full_bytes=p.stat().st_size)
    return secs


class ArticleDeleted(Exception):
    """The article was deleted while it was being processed."""


def _still_there(db, article_id: str) -> None:
    if db.get(article_id) is None:
        raise ArticleDeleted(article_id)


def process(row: dict, deps: Deps) -> None:
    """Run every stage for one article. Never raises; failures land in the row.

    The article can be deleted mid-way (DELETE removes its row and folder while this runs).
    Stages check for that and stop early, and whatever was written after the delete is
    removed at the end, so no orphaned audio is left on disk."""
    article_id = row["id"]
    db = deps.db
    folder = article_dir(deps.articles_dir, article_id)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        # 1. Get the text: from what the phone captured, or by fetching the link.
        db.update(article_id, status="fetching", error=None)
        captured_text = folder / CAPTURED_TEXT
        captured_html = folder / CAPTURED_HTML
        if captured_text.exists():
            text = captured_text.read_text(encoding="utf-8").strip()
            if len(text.split()) < 5:
                raise ex.ExtractionError("There's too little text to read.")
            art = ex.Article(url=row.get("url") or "", title=first_line_title(text), author=None,
                             site_name=None, published_at=None, text=text)
        else:
            if captured_html.exists():
                html, page_url = captured_html.read_text(encoding="utf-8"), row["url"]
            else:
                page = deps.fetcher(row["url"])
                (folder / "source.html").write_text(page.html, encoding="utf-8")
                html, page_url = page.html, page.url
            art = ex.extract(html, page_url)
            text = art.text
        if len(text) > deps.max_article_chars:
            text = text[: deps.max_article_chars].rsplit(" ", 1)[0] + " …"
            log.info("article %s cut to %d characters", article_id, deps.max_article_chars)
        text_path(deps.articles_dir, article_id).write_text(text, encoding="utf-8")
        db.update(
            article_id,
            title=row.get("title") or art.title or row.get("url") or "Untitled",
            author=art.author or row.get("author"),
            site_name=art.site_name or row.get("site_name"),
            published_at=art.published_at or row.get("published_at"),
            word_count=len(text.split()),
        )
        _still_there(db, article_id)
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
        try:  # searchable from here on, even before the audio is done
            db.index_article(article_id, title=row.get("title"), summary=summary, body=text)
        except Exception:  # noqa: BLE001 - search is a bonus; never fail the article over it
            log.exception("couldn't index article %s for search", article_id)

        # 3. Speak.
        _still_there(db, article_id)
        db.update(article_id, status="speaking")
        secs = speak(row, text, summary, deps)
        db.update(article_id, status="ready", error=None)
        log.info("article %s ready (%.0fs of audio)", article_id, secs)
    except ArticleDeleted:
        log.info("article %s was deleted while processing; stopped", article_id)
    except (ex.ExtractionError, TTSError) as e:
        db.update(article_id, status="failed", error=str(e))
        log.warning("article %s failed: %s", article_id, e)
    except Exception as e:  # noqa: BLE001 - keep the worker alive
        log.exception("article %s crashed", article_id)
        db.update(article_id, status="failed", error=f"Unexpected error: {e.__class__.__name__}")
    finally:
        # Deleted at any point, including during the last render: clear what this run wrote.
        if db.get(article_id) is None:
            remove_files(deps.articles_dir, article_id)
