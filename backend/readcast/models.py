"""Request and response shapes for the HTTP API."""

from __future__ import annotations

from pydantic import BaseModel, Field, HttpUrl, model_validator

WORDS_PER_MINUTE = 238


class SaveRequest(BaseModel):
    """Save a link, a link with the page as the phone saw it, or plain text.

    - {url}: the server fetches the page (signed out).
    - {url, html}: the page as Safari rendered it, signed in to your own subscriptions;
      the server extracts it instead of fetching, so paywalled articles you can read work.
    - {text, title?, url?}: plain text (a note, a pasted newsletter); nothing is fetched.
    """

    url: HttpUrl | None = None
    title: str | None = Field(default=None, max_length=500)
    html: str | None = Field(default=None, max_length=8_000_000)
    text: str | None = Field(default=None, max_length=400_000)

    @model_validator(mode="after")
    def _one_source(self) -> "SaveRequest":
        if self.html is not None and self.text is not None:
            raise ValueError("Send html or text, not both.")
        if self.html is not None and self.url is None:
            raise ValueError("A captured page needs its url.")
        if self.url is None and not (self.text or "").strip():
            raise ValueError("Send a url or some text.")
        return self


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=40)
    voice: bool = False  # the answer will be spoken: shorter, no Markdown


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1500)


class Source(BaseModel):
    url: str  # "" for a saved note with no link
    title: str
    article_id: str | None = None  # set when the source is an item in the library


class ChatMessageOut(BaseModel):
    id: int
    role: str
    text: str
    sources: list[Source]
    voice: bool
    created_at: str


class ConversationOut(BaseModel):
    id: str
    article_id: str | None  # None: a conversation about the whole library
    title: str
    message_count: int
    created_at: str
    updated_at: str


class ConversationDetail(ConversationOut):
    messages: list[ChatMessageOut]


class WebSignIn(BaseModel):
    token: str = Field(max_length=500)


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


class SearchHit(BaseModel):
    article: ArticleOut
    snippet: str  # the best-matching passage; matched words are wrapped in ** **


class SearchResults(BaseModel):
    query: str
    items: list[SearchHit]
