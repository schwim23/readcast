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

-- "Discuss": conversations about one article, or about the whole library (article_id NULL).
-- Messages keep exactly what was sent to and received from Claude (content_json, API form)
-- so each later turn replays the history unchanged; text and sources are the readable copy
-- the apps show (empty text marks a tool step the apps don't show).
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    article_id TEXT REFERENCES articles(id) ON DELETE CASCADE,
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

# Full-text index over every article's title, summary and text, for search and for
# Discuss across the library. Kept in step by the pipeline; rebuilt for missing rows at start.
FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5(
    title, summary, body, article_id UNINDEXED,
    tokenize = 'porter unicode61 remove_diacritics 2'
);
"""

# Counted as a visible message: questions and answers, not tool steps (stored with no text).
VISIBLE = "m.role IN ('user', 'assistant') AND m.text != ''"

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
            self._migrate(conn)
            conn.executescript(SCHEMA)
            conn.executescript(FTS_SCHEMA)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """Bring an older database up to date. Each step checks before it changes anything."""
        cols = {r["name"]: r for r in conn.execute("PRAGMA table_info(conversations)")}
        if cols.get("article_id") is not None and cols["article_id"]["notnull"]:
            # v1.3: library conversations have no article. SQLite can't drop NOT NULL in
            # place, so rebuild the table; foreign keys go off first so dropping it doesn't
            # cascade into the messages.
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.executescript("""
                BEGIN;
                CREATE TABLE conversations_new (
                    id TEXT PRIMARY KEY,
                    article_id TEXT REFERENCES articles(id) ON DELETE CASCADE,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                INSERT INTO conversations_new SELECT id, article_id, title, created_at, updated_at
                    FROM conversations;
                DROP TABLE conversations;
                ALTER TABLE conversations_new RENAME TO conversations;
                COMMIT;
            """)
            conn.execute("PRAGMA foreign_keys=ON")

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
            c.execute("DELETE FROM articles_fts WHERE article_id = ?", (article_id,))
        return cur.rowcount > 0

    # ---- search index -------------------------------------------------------

    def index_article(self, article_id: str, *, title: str | None, summary: str | None, body: str) -> None:
        with self._lock, self.conn() as c:
            c.execute("DELETE FROM articles_fts WHERE article_id = ?", (article_id,))
            c.execute("INSERT INTO articles_fts (title, summary, body, article_id) VALUES (?, ?, ?, ?)",
                      (title or "", summary or "", body, article_id))

    def unindexed(self) -> list[dict[str, Any]]:
        """Articles with text (ready, or summarized but still speaking) that aren't in the index."""
        with self.conn() as c:
            rows = c.execute(
                "SELECT * FROM articles WHERE status IN ('ready', 'speaking') AND id NOT IN"
                " (SELECT article_id FROM articles_fts) ORDER BY created_at").fetchall()
        return [dict(r) for r in rows]

    def search(self, match: str, *, limit: int = 20) -> list[dict[str, Any]]:
        """Best matches for an FTS5 query: article rows plus `snippet` (hits wrapped in **)."""
        with self.conn() as c:
            rows = c.execute(
                "SELECT a.*, snippet(articles_fts, -1, '**', '**', '…', 24) AS snippet,"
                " bm25(articles_fts, 10.0, 4.0, 1.0) AS score"
                " FROM articles_fts JOIN articles a ON a.id = articles_fts.article_id"
                " WHERE articles_fts MATCH ? ORDER BY score LIMIT ?", (match, limit)).fetchall()
        return [dict(r) for r in rows]

    def recent(self, *, since: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        """Newest searchable articles, optionally saved on or after `since` (ISO time)."""
        with self.conn() as c:
            rows = c.execute(
                "SELECT * FROM articles WHERE status IN ('ready', 'speaking') AND created_at >= ?"
                " ORDER BY created_at DESC, rowid DESC LIMIT ?", (since or "", limit)).fetchall()
        return [dict(r) for r in rows]

    def library_stats(self) -> dict[str, Any]:
        with self.conn() as c:
            row = c.execute("SELECT COUNT(*) AS n, MIN(created_at) AS first, MAX(created_at) AS last"
                            " FROM articles WHERE status IN ('ready', 'speaking')").fetchone()
        return dict(row)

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

    def create_conversation(self, article_id: str | None, title: str) -> dict[str, Any]:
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
                f" AND {VISIBLE}) AS message_count FROM conversations c WHERE c.id = ?",
                (cid,)).fetchone()
        return dict(row) if row else None

    def list_conversations(self, article_id: str | None) -> list[dict[str, Any]]:
        """One article's conversations, or the library's when article_id is None."""
        where = "c.article_id = ?" if article_id is not None else "c.article_id IS NULL"
        args = (article_id,) if article_id is not None else ()
        with self.conn() as c:
            rows = c.execute(
                "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id"
                f" AND {VISIBLE}) AS message_count FROM conversations c"
                f" WHERE {where} ORDER BY c.updated_at DESC, c.rowid DESC", args).fetchall()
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
