"""Search across everything saved, and the tools Claude uses to discuss the whole library.

Search is SQLite FTS5 (BM25 ranking, Porter stemming), so it needs no extra service or
model and works the moment an article's text is ready. Discuss across the library hands
Claude three small tools over that index (search, recent saves, read one article); Claude
rewrites queries and searches again when the first words miss, which covers most of what
embeddings would add for one person's library.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .db import Database
from .pipeline import text_path

log = logging.getLogger(__name__)

READ_CHARS = 20_000  # one read_article page
SUMMARY_PREVIEW = 400

_WORD = re.compile(r"\w+", re.UNICODE)


def fts_query(text: str, *, any_word: bool = False) -> str | None:
    """Free text to an FTS5 MATCH expression: every word must appear (prefix match for words
    of 3+ letters), or with any_word, at least one. None when there is nothing to search for."""
    words = [w for w in _WORD.findall(text.lower()) if w not in ("and", "or", "not", "near")][:12]
    if not words:
        return None
    terms = [f'"{w}"*' if len(w) >= 3 else f'"{w}"' for w in words]
    return (" OR " if any_word else " ").join(terms)


def search(db: Database, text: str, *, limit: int = 20) -> list[dict[str, Any]]:
    """Articles matching all the words, best first; falls back to any word when none match all."""
    query = fts_query(text)
    if query is None:
        return []
    hits = db.search(query, limit=limit)
    if not hits and " " in query:
        hits = db.search(fts_query(text, any_word=True) or query, limit=limit)
    return hits


def index_article(db: Database, articles_dir: Path, row: dict[str, Any], text: str | None = None) -> None:
    if text is None:
        p = text_path(articles_dir, row["id"])
        if not p.exists():
            return
        text = p.read_text(encoding="utf-8")
    db.index_article(row["id"], title=row.get("title"), summary=row.get("summary"), body=text)


def backfill_index(db: Database, articles_dir: Path) -> int:
    """Index articles saved before search existed (or whose indexing was interrupted)."""
    n = 0
    for row in db.unindexed():
        try:
            index_article(db, articles_dir, row)
            n += 1
        except Exception:  # one bad file shouldn't stop the rest
            log.exception("couldn't index article %s", row["id"])
    if n:
        log.info("added %d article(s) to the search index", n)
    return n


# ---------------------------------------------------------------- tools for Claude


TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_library",
        "description": (
            "Full-text search over everything the person has saved in Readcast (articles, notes, "
            "newsletters): titles, summaries and full text. Returns the best matches with a "
            "snippet and the start of each summary. Matching is by words (stemmed), not meaning, "
            "so try synonyms, names or narrower terms if a search misses."),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "A few keywords, e.g. 'solid state battery'"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 15,
                          "description": "How many results (default 8)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "recent_saves",
        "description": ("The newest saved items, optionally only those saved in the last N days. Use "
                        "for questions like 'what did I save this week'."),
        "input_schema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 3650,
                         "description": "Only items saved in the last N days"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 30, "description": "Default 15"},
            },
        },
    },
    {
        "name": "read_article",
        "description": (f"Read one saved item by its id: its details, summary and text, "
                        f"{READ_CHARS:,} characters at a time. Pass offset to read further."),
        "input_schema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "The id from search_library or recent_saves"},
                "offset": {"type": "integer", "minimum": 0, "description": "Character offset (default 0)"},
            },
            "required": ["id"],
        },
    },
]
TOOL_NAMES = {t["name"] for t in TOOLS}


class ToolInputError(ValueError):
    pass


def _int(args: dict, key: str, default: int, lo: int, hi: int) -> int:
    v = args.get(key, default)
    if v is None:
        return default
    if isinstance(v, bool) or not isinstance(v, int):
        raise ToolInputError(f"'{key}' must be a whole number")
    return max(lo, min(hi, v))


def _str(args: dict, key: str, max_len: int) -> str:
    v = args.get(key)
    if not isinstance(v, str) or not v.strip():
        raise ToolInputError(f"'{key}' must be a non-empty string")
    return v.strip()[:max_len]


def _card(row: dict[str, Any]) -> dict[str, Any]:
    summary = (row.get("summary") or "").strip()
    if len(summary) > SUMMARY_PREVIEW:
        summary = summary[:SUMMARY_PREVIEW].rsplit(" ", 1)[0] + " …"
    card = {"id": row["id"], "title": row.get("title") or row.get("url") or "Untitled",
            "source": row.get("site_name") or None, "saved": (row.get("created_at") or "")[:10],
            "words": row.get("word_count"), "summary": summary or None}
    if row.get("snippet"):
        card["snippet"] = row["snippet"]
    return {k: v for k, v in card.items() if v is not None}


class LibraryTools:
    """Runs Claude's tool calls against the library and remembers which items it used."""

    def __init__(self, db: Database, articles_dir: Path, *, now: datetime | None = None):
        self.db, self.articles_dir = db, articles_dir
        self.now = now
        self.seen: dict[str, dict[str, Any]] = {}  # id -> row, in the order Claude met them
        self.read: list[str] = []  # ids Claude opened

    def overview(self) -> str:
        stats = self.db.library_stats()
        today = (self.now or datetime.now(UTC)).date().isoformat()
        if not stats["n"]:
            return f"Today is {today}. The library is empty."
        return (f"Today is {today}. The library holds {stats['n']} saved items, saved between "
                f"{stats['first'][:10]} and {stats['last'][:10]}.")

    def run(self, name: str, args: Any) -> tuple[str, bool]:
        """Returns (result text, is_error)."""
        if not isinstance(args, dict):
            return json.dumps({"INVALID_JSON": str(args)}), True
        try:
            if name == "search_library":
                return self._search(args), False
            if name == "recent_saves":
                return self._recent(args), False
            if name == "read_article":
                return self._read(args), False
            return f"Unknown tool {name!r}.", True
        except ToolInputError as e:
            return f"Invalid input: {e}.", True

    def _remember(self, rows: list[dict[str, Any]]) -> None:
        for r in rows:
            self.seen.setdefault(r["id"], r)

    def _search(self, args: dict) -> str:
        query = _str(args, "query", 300)
        rows = search(self.db, query, limit=_int(args, "limit", 8, 1, 15))
        self._remember(rows)
        if not rows:
            return json.dumps({"query": query, "results": [], "note": "No matches. Try other words."})
        return json.dumps({"query": query, "results": [_card(r) for r in rows]}, ensure_ascii=False)

    def _recent(self, args: dict) -> str:
        days = args.get("days")
        since = None
        if days is not None:
            since = ((self.now or datetime.now(UTC)) - timedelta(days=_int(args, "days", 7, 1, 3650))).isoformat()
        rows = self.db.recent(since=since, limit=_int(args, "limit", 15, 1, 30))
        self._remember(rows)
        return json.dumps({"results": [_card(r) for r in rows]}, ensure_ascii=False)

    def _read(self, args: dict) -> str:
        article_id = _str(args, "id", 40)
        offset = _int(args, "offset", 0, 0, 10_000_000)
        row = self.db.get(article_id)
        p = text_path(self.articles_dir, article_id)
        if row is None or not p.exists():
            return json.dumps({"error": f"No readable item with id {article_id!r}."})
        text = p.read_text(encoding="utf-8")
        self.seen.setdefault(article_id, row)
        if article_id not in self.read:
            self.read.append(article_id)
        out: dict[str, Any] = {k: v for k, v in {
            "id": article_id, "title": row.get("title"), "source": row.get("site_name"),
            "author": row.get("author"), "published": row.get("published_at"),
            "saved": (row.get("created_at") or "")[:10], "link": row.get("url"),
        }.items() if v}
        if offset == 0 and row.get("summary"):
            out["summary"] = row["summary"]
        page = text[offset:offset + READ_CHARS]
        out["text"] = page
        end = offset + len(page)
        out["more"] = (f"{len(text) - end:,} more characters; call again with offset {end}"
                       if end < len(text) else "end of text")
        return json.dumps(out, ensure_ascii=False)

    def sources(self, limit: int = 6) -> list[dict[str, str]]:
        """Library items behind an answer: the ones Claude opened, else the top search hits."""
        ids = self.read or list(self.seen)[:3]
        out = []
        for article_id in ids[:limit]:
            row = self.seen.get(article_id) or self.db.get(article_id)
            if row is None:
                continue
            out.append({"url": row.get("url") or "", "title": row.get("title") or "Untitled",
                        "article_id": article_id})
        return out
