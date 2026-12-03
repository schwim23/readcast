"""SQLite storage for article metadata, job state and article conversations.

One process. The worker thread and the API share a connection
factory; WAL mode lets reads continue while the worker writes.
"""

from __future__ import annotations

import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    id TEXT PRIMARY KEY,
    source_type TEXT NOT NULL DEFAULT 'url',   -- 'url' in v1; 'text' and 'email' in v2
    url TEXT,
    url_key TEXT,                               -- normalized URL for de-duplication
    title TEXT,
    site_name TEXT,
    author TEXT,
    published_at TEXT,
    word_count INTEGER,
    status TEXT NOT NULL DEFAULT 'queued',      -- queued|fetching|summarizing|speaking|ready|failed
    error TEXT,
    summary TEXT,
    summary_error TEXT,
    audio_full_seconds REAL,
    audio_full_bytes INTEGER,
    audio_summary_seconds REAL,
    audio_summary_bytes INTEGER,
    is_read INTEGER NOT NULL DEFAULT 0,
    progress_seconds REAL NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_articles_status ON articles(status, created_at);
CREATE INDEX IF NOT EXISTS idx_articles_created ON articles(created_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_articles_url_key ON articles(url_key) WHERE url_key IS NOT NULL;

-- "Discuss": conversations about one article. Messages keep exactly what was sent to and
-- received from Claude (content_json, API form) so each later turn replays the history
-- unchanged; text and sources are the readable copy the apps show.
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conversations_article ON conversations(article_id, updated_at);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL,                 -- user | assistant | system (system = per-turn note)
    content_json TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    sources_json TEXT NOT NULL DEFAULT '[]',
    voice INTEGER NOT NULL DEFAULT 0,
    usage_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, id);
"""

IN_PROGRESS = ("fetching", "summarizing", "speaking")

UPDATABLE = {
    "source_type", "url", "title", "site_name", "author", "published_at", "word_count", "status",
    "error", "summary", "summary_error", "audio_full_seconds", "audio_full_bytes",
    "audio_summary_seconds", "audio_summary_bytes", "is_read", "progress_seconds", "attempts",
}


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()  # serialize writes across threads
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def conn(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    # ---- writes -------------------------------------------------------------

    def create_article(self, *, url: str | None, url_key: str | None, title: str | None = None,
                       source_type: str = "url", status: str = "queued") -> dict[str, Any]:
        ts = now_iso()
        article_id = uuid.uuid4().hex[:12]
        with self._lock, self.conn() as c:
            c.execute(
                "INSERT INTO articles (id, source_type, url, url_key, title, status, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (article_id, source_type, url, url_key, title, status, ts, ts),
            )
        return self.get(article_id)  # type: ignore[return-value]

    def update(self, article_id: str, **fields: Any) -> dict[str, Any] | None:
        bad = set(fields) - UPDATABLE
        if bad:
            raise ValueError(f"Not updatable: {sorted(bad)}")
        if not fields:
            return self.get(article_id)
        fields["updated_at"] = now_iso()
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self._lock, self.conn() as c:
            c.execute(f"UPDATE articles SET {cols} WHERE id = ?", (*fields.values(), article_id))
        return self.get(article_id)

    def delete(self, article_id: str) -> bool:
        with self._lock, self.conn() as c:
            cur = c.execute("DELETE FROM articles WHERE id = ?", (article_id,))
        return cur.rowcount > 0

    def claim_next(self) -> dict[str, Any] | None:
        """Atomically move the oldest queued article to 'fetching' and return it."""
        with self._lock, self.conn() as c:
            row = c.execute(
                "UPDATE articles SET status = 'fetching', attempts = attempts + 1, updated_at = ?"
                " WHERE id = (SELECT id FROM articles WHERE status = 'queued'"
                "             ORDER BY created_at, rowid LIMIT 1)"
                " RETURNING *",
                (now_iso(),),
            ).fetchone()
        return dict(row) if row else None

    def requeue_stale(self) -> int:
        """After a crash or restart, put half-done work back in the queue."""
        marks = ",".join("?" * len(IN_PROGRESS))
        with self._lock, self.conn() as c:
            cur = c.execute(
                f"UPDATE articles SET status = 'queued', updated_at = ? WHERE status IN ({marks})",
                (now_iso(), *IN_PROGRESS),
            )
        return cur.rowcount

    # ---- conversations ------------------------------------------------------

    def create_conversation(self, article_id: str, title: str) -> dict[str, Any]:
        ts = now_iso()
        cid = uuid.uuid4().hex[:12]
        with self._lock, self.conn() as c:
            c.execute("INSERT INTO conversations (id, article_id, title, created_at, updated_at)"
                      " VALUES (?, ?, ?, ?, ?)", (cid, article_id, title[:200], ts, ts))
        return self.get_conversation(cid)  # type: ignore[return-value]

    def get_conversation(self, cid: str) -> dict[str, Any] | None:
        with self.conn() as c:
            row = c.execute(
                "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id"
                " AND m.role IN ('user', 'assistant')) AS message_count FROM conversations c WHERE c.id = ?",
                (cid,)).fetchone()
        return dict(row) if row else None

    def list_conversations(self, article_id: str) -> list[dict[str, Any]]:
        with self.conn() as c:
            rows = c.execute(
                "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id"
                " AND m.role IN ('user', 'assistant')) AS message_count FROM conversations c"
                " WHERE c.article_id = ? ORDER BY c.updated_at DESC, c.rowid DESC", (article_id,)).fetchall()
        return [dict(r) for r in rows]

    def delete_conversation(self, cid: str) -> bool:
        with self._lock, self.conn() as c:
            cur = c.execute("DELETE FROM conversations WHERE id = ?", (cid,))
        return cur.rowcount > 0

    def messages(self, cid: str) -> list[dict[str, Any]]:
        with self.conn() as c:
            rows = c.execute("SELECT * FROM messages WHERE conversation_id = ? ORDER BY id", (cid,)).fetchall()
        return [dict(r) for r in rows]

    def add_messages(self, cid: str, rows: list[dict[str, Any]]) -> None:
        """Append one whole turn atomically, so history never holds half a turn."""
        ts = now_iso()
        with self._lock, self.conn() as c:
            for r in rows:
                c.execute(
                    "INSERT INTO messages (conversation_id, role, content_json, text, sources_json, voice,"
                    " usage_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (cid, r["role"], r["content_json"], r.get("text", ""), r.get("sources_json", "[]"),
                     int(r.get("voice", False)), r.get("usage_json"), ts))
            c.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (ts, cid))

    # ---- reads --------------------------------------------------------------

    def get(self, article_id: str) -> dict[str, Any] | None:
        with self.conn() as c:
            row = c.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
        return dict(row) if row else None

    def get_by_url_key(self, url_key: str) -> dict[str, Any] | None:
        with self.conn() as c:
            row = c.execute("SELECT * FROM articles WHERE url_key = ?", (url_key,)).fetchone()
        return dict(row) if row else None

    def list(
        self, *, limit: int = 50, offset: int = 0, status: str | None = None, unread: bool = False
    ) -> tuple[list[dict[str, Any]], int]:
        where, args = [], []
        if status:
            where.append("status = ?")
            args.append(status)
        if unread:
            where.append("is_read = 0")
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        with self.conn() as c:
            total = c.execute(f"SELECT COUNT(*) FROM articles {clause}", args).fetchone()[0]
            rows = c.execute(
                f"SELECT * FROM articles {clause} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?",
                (*args, limit, offset),
            ).fetchall()
        return [dict(r) for r in rows], total
