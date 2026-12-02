"""Request and response shapes for the HTTP API."""

from __future__ import annotations

from pydantic import BaseModel, Field, HttpUrl

WORDS_PER_MINUTE = 238


class SaveRequest(BaseModel):
    url: HttpUrl
    title: str | None = Field(default=None, max_length=500)


class ArticlePatch(BaseModel):
    is_read: bool | None = None
    progress_seconds: float | None = Field(default=None, ge=0)


class AudioInfo(BaseModel):
    url: str
    seconds: float
    bytes: int


class ArticleOut(BaseModel):
    id: str
    source_type: str
    url: str | None
    title: str | None
    site_name: str | None
    author: str | None
    published_at: str | None
    word_count: int | None
    reading_minutes: int | None
    status: str
    error: str | None
    summary: str | None
    summary_error: str | None
    audio_full: AudioInfo | None
    audio_summary: AudioInfo | None
    is_read: bool
    progress_seconds: float
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row: dict) -> "ArticleOut":
        def audio(kind: str) -> AudioInfo | None:
            secs, size = row.get(f"audio_{kind}_seconds"), row.get(f"audio_{kind}_bytes")
            if secs is None or size is None:
                return None
            return AudioInfo(url=f"/api/articles/{row['id']}/audio/{kind}", seconds=secs, bytes=size)

        wc = row.get("word_count")
        return cls(
            id=row["id"],
            source_type=row["source_type"],
            url=row.get("url"),
            title=row.get("title"),
            site_name=row.get("site_name"),
            author=row.get("author"),
            published_at=row.get("published_at"),
            word_count=wc,
            reading_minutes=max(1, round(wc / WORDS_PER_MINUTE)) if wc else None,
            status=row["status"],
            error=row.get("error"),
            summary=row.get("summary"),
            summary_error=row.get("summary_error"),
            audio_full=audio("full"),
            audio_summary=audio("summary"),
            is_read=bool(row.get("is_read")),
            progress_seconds=row.get("progress_seconds") or 0.0,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )


class ArticleList(BaseModel):
    items: list[ArticleOut]
    total: int
