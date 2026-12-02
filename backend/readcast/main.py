"""HTTP API for the Readcast iOS app.

Run locally:   uvicorn readcast.main:app --reload
In Docker:     see docker-compose.yml (binds to 127.0.0.1; Tailscale serve fronts it)
"""

from __future__ import annotations

import hmac
import logging
from pathlib import Path
from contextlib import asynccontextmanager
from functools import partial

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import __version__
from .config import Settings, get_settings
from .db import Database
from .extract import fetch
from .models import ArticleList, ArticleOut, ArticlePatch, SaveRequest
from .pipeline import AUDIO_KINDS, Deps, audio_path, remove_files, text_path
from .summarize import build_summarizer
from .tts import build_engine
from .urlguard import normalize_url
from .worker import Worker

STATIC_DIR = Path(__file__).parent / "static"
ICONS = {
    "favicon.ico": "image/x-icon",
    "favicon.svg": "image/svg+xml",
    "favicon-32.png": "image/png",
    "apple-touch-icon.png": "image/png",
}

log = logging.getLogger("readcast")
bearer = HTTPBearer(auto_error=False)


def build_deps(settings: Settings) -> Deps:
    settings.articles_dir.mkdir(parents=True, exist_ok=True)
    return Deps(
        db=Database(settings.db_path),
        articles_dir=settings.articles_dir,
        summarizer=build_summarizer(settings.summarizer, settings.summary_model, settings.summary_effort),
        engine=build_engine(settings),
        fetcher=partial(
            fetch,
            user_agent=settings.user_agent,
            timeout=settings.fetch_timeout_seconds,
            max_bytes=settings.max_download_bytes,
            allow_private=settings.allow_private_urls,
        ),
        max_article_chars=settings.max_article_chars,
        chunk_chars=settings.tts_chunk_chars,
        bitrate=settings.audio_bitrate,
    )


def create_app(settings: Settings | None = None, deps: Deps | None = None) -> FastAPI:
    settings = settings or get_settings()
    deps = deps or build_deps(settings)
    worker = Worker(deps, poll_seconds=settings.worker_poll_seconds)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.worker_enabled:
            worker.start()
        yield
        if settings.worker_enabled:
            worker.stop()

    app = FastAPI(title="Readcast", version=__version__, lifespan=lifespan)
    app.state.deps = deps
    app.state.worker = worker

    def require_token(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:
        if creds is None or not hmac.compare_digest(creds.credentials.encode(), settings.api_token.encode()):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing or wrong token",
                                headers={"WWW-Authenticate": "Bearer"})

    def get_row(article_id: str) -> dict:
        row = deps.db.get(article_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such article")
        return row

    @app.get("/health")
    def health() -> dict:
        return {
            "ok": True,
            "version": __version__,
            "tts_engine": deps.engine.name,
            "summarizer": deps.summarizer.name,
        }

    def icon_route(name: str, media_type: str) -> None:
        def serve() -> FileResponse:
            return FileResponse(
                STATIC_DIR / name,
                media_type=media_type,
                headers={"Cache-Control": "public, max-age=604800"},
            )

        app.add_api_route(f"/{name}", serve, methods=["GET"], include_in_schema=False)

    for name, media_type in ICONS.items():  # no auth: browsers fetch these unprompted
        icon_route(name, media_type)

    auth = [Depends(require_token)]

    @app.post("/api/articles", response_model=ArticleOut, dependencies=auth)
    def save_article(body: SaveRequest, response: Response) -> ArticleOut:
        url = str(body.url)
        key = normalize_url(url)
        existing = deps.db.get_by_url_key(key)
        if existing:
            # Saving the same link again: retry it if it failed, otherwise return it.
            if existing["status"] == "failed":
                existing = deps.db.update(existing["id"], status="queued", error=None)
                worker.notify()
            response.status_code = status.HTTP_200_OK
            return ArticleOut.from_row(existing)  # type: ignore[arg-type]
        row = deps.db.create_article(url=url, url_key=key, title=body.title)
        worker.notify()
        response.status_code = status.HTTP_201_CREATED
        return ArticleOut.from_row(row)

    @app.get("/api/articles", response_model=ArticleList, dependencies=auth)
    def list_articles(
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
        status_: str | None = Query(None, alias="status"),
        unread: bool = False,
    ) -> ArticleList:
        rows, total = deps.db.list(limit=limit, offset=offset, status=status_, unread=unread)
        return ArticleList(items=[ArticleOut.from_row(r) for r in rows], total=total)

    @app.get("/api/articles/{article_id}", response_model=ArticleOut, dependencies=auth)
    def get_article(article_id: str) -> ArticleOut:
        return ArticleOut.from_row(get_row(article_id))

    @app.get("/api/articles/{article_id}/text", response_class=PlainTextResponse, dependencies=auth)
    def get_text(article_id: str) -> PlainTextResponse:
        get_row(article_id)
        p = text_path(deps.articles_dir, article_id)
        if not p.exists():
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Text isn't ready yet")
        return PlainTextResponse(p.read_text(encoding="utf-8"))

    @app.get("/api/articles/{article_id}/audio/{kind}", dependencies=auth)
    def get_audio(article_id: str, kind: str, request: Request) -> FileResponse:
        if kind not in AUDIO_KINDS:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Audio kind is 'full' or 'summary'")
        get_row(article_id)
        p = audio_path(deps.articles_dir, article_id, kind)
        if not p.exists():
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Audio isn't ready yet")
        # FileResponse answers Range requests, which AVPlayer uses to stream and seek.
        return FileResponse(p, media_type="audio/mp4", filename=f"{article_id}-{kind}.m4a",
                            content_disposition_type="inline")

    @app.patch("/api/articles/{article_id}", response_model=ArticleOut, dependencies=auth)
    def patch_article(article_id: str, body: ArticlePatch) -> ArticleOut:
        get_row(article_id)
        fields = {}
        if body.is_read is not None:
            fields["is_read"] = int(body.is_read)
        if body.progress_seconds is not None:
            fields["progress_seconds"] = body.progress_seconds
        return ArticleOut.from_row(deps.db.update(article_id, **fields))  # type: ignore[arg-type]

    @app.post("/api/articles/{article_id}/retry", response_model=ArticleOut, dependencies=auth)
    def retry_article(article_id: str) -> ArticleOut:
        row = get_row(article_id)
        if row["status"] not in ("failed", "ready"):
            raise HTTPException(status.HTTP_409_CONFLICT, "Article is still being processed")
        row = deps.db.update(article_id, status="queued", error=None)
        worker.notify()
        return ArticleOut.from_row(row)  # type: ignore[arg-type]

    @app.delete("/api/articles/{article_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=auth)
    def delete_article(article_id: str) -> Response:
        get_row(article_id)
        deps.db.delete(article_id)
        remove_files(deps.articles_dir, article_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return app


def _lazy_app() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return create_app()


# uvicorn readcast.main:app  (built on first import so tests can use create_app directly)
def __getattr__(name: str):
    if name == "app":
        global app
        app = _lazy_app()
        return app
    raise AttributeError(name)
