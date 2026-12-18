"""HTTP API for the Readcast iOS app and web client.

Run locally:   uvicorn readcast.main:app --reload
In Docker:     see docker-compose.yml (binds to 127.0.0.1; Tailscale serve fronts it)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import tempfile
import threading
from pathlib import Path
from contextlib import asynccontextmanager
from functools import partial

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import __version__
from .config import Settings, get_settings
from .db import Database
from .extract import fetch
from .mikecast import build_scheduler as build_mikecast_scheduler
from .chat import ChatError, build_chatter, dumps
from .library import LibraryTools, backfill_index
from .library import search as search_library
from .models import (ArticleList, ArticleOut, ArticlePatch, ChatMessageOut, ChatRequest, ConversationDetail,
                     ConversationOut, SaveRequest, SearchHit, SearchResults, SpeakRequest, WebSignIn)
from .textprep import speech_text
from .db import IN_PROGRESS
from .pipeline import (AUDIO_KINDS, Deps, audio_path, first_line_title, remove_files, save_captured,
                       text_path)
from .summarize import build_summarizer
from .tts import TTSError, build_engine
from .urlguard import normalize_url
from .worker import Worker

STATIC_DIR = Path(__file__).parent / "static"
ICONS = {
    "favicon.ico": "image/x-icon",
    "favicon.svg": "image/svg+xml",
    "favicon-32.png": "image/png",
    "apple-touch-icon.png": "image/png",
}

WEB_DIR = STATIC_DIR / "web"
WEB_FILES = {
    "app.js": "text/javascript; charset=utf-8",
    "app.css": "text/css; charset=utf-8",
}
# The web client is plain HTML/CSS/JS with no inline code, so a strict policy fits.
WEB_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; media-src 'self' blob:; style-src 'self'; "
        "script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-cache",
}
SESSION_COOKIE = "readcast_session"
# Cookie-authenticated requests that change something must carry this header. Browsers
# won't add a custom header to a cross-site request without a CORS preflight we never
# answer, so together with SameSite=Strict this stops cross-site request forgery.
CSRF_HEADER = "x-readcast-web"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

log = logging.getLogger("readcast")
bearer = HTTPBearer(auto_error=False)


def web_session_value(api_token: str) -> str:
    """The browser cookie: derived from the API token, so the token itself never sits in a
    cookie, and changing READCAST_API_TOKEN signs every browser out."""
    return hmac.new(api_token.encode(), b"readcast-web-session-v1", hashlib.sha256).hexdigest()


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
        chatter=build_chatter(settings.chat, settings.chat_model, settings.chat_effort,
                              settings.chat_max_searches),
        speech_engine=build_engine(settings),
    )


AUDIO_TYPES = {"wav": "audio/wav", "mp3": "audio/mpeg"}


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {dumps(data)}\n\n"


def message_out(row: dict) -> ChatMessageOut:
    return ChatMessageOut(id=row["id"], role=row["role"], text=row["text"],
                          sources=json.loads(row["sources_json"] or "[]"), voice=bool(row["voice"]),
                          created_at=row["created_at"])


def create_app(settings: Settings | None = None, deps: Deps | None = None) -> FastAPI:
    settings = settings or get_settings()
    deps = deps or build_deps(settings)
    worker = Worker(deps, poll_seconds=settings.worker_poll_seconds)
    mikecast = build_mikecast_scheduler(settings, deps, notify=worker.notify) if settings.mikecast_enabled else None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Articles saved before search existed get indexed now (quick: a few ms each).
        threading.Thread(target=backfill_index, args=(deps.db, deps.articles_dir), daemon=True,
                         name="search-backfill").start()
        if settings.worker_enabled:
            worker.start()
        if mikecast:
            mikecast.start()
        yield
        if mikecast:
            mikecast.stop()
        if settings.worker_enabled:
            worker.stop()

    app = FastAPI(title="Readcast", version=__version__, lifespan=lifespan)
    app.state.deps = deps
    app.state.worker = worker
    app.state.mikecast = mikecast

    session_value = web_session_value(settings.api_token)

    def token_ok(token: str) -> bool:
        return hmac.compare_digest(token.encode(), settings.api_token.encode())

    def require_token(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> None:
        # The iOS app sends the bearer token; the web client sends the session cookie.
        if creds is not None and token_ok(creds.credentials):
            return
        cookie = request.cookies.get(SESSION_COOKIE)
        if creds is None and cookie and hmac.compare_digest(cookie.encode(), session_value.encode()):
            if request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != "1":
                raise HTTPException(status.HTTP_403_FORBIDDEN, "Missing X-Readcast-Web header")
            return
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
            "commit": settings.commit,
            "tts_engine": deps.engine.name,
            "summarizer": deps.summarizer.name,
            "chat": deps.chatter.name if deps.chatter is not None else "none",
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

    # Web client. The page and its assets hold no data, so they need no auth; everything
    # they show comes from /api/* with the session cookie.
    def web_index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html", media_type="text/html; charset=utf-8", headers=WEB_HEADERS)

    app.add_api_route("/", web_index, methods=["GET"], include_in_schema=False)

    @app.get("/app", include_in_schema=False)
    def web_app_redirect() -> RedirectResponse:
        return RedirectResponse("/", status_code=status.HTTP_308_PERMANENT_REDIRECT)

    def web_asset(name: str, media_type: str) -> None:
        def serve() -> FileResponse:
            return FileResponse(WEB_DIR / name, media_type=media_type, headers=WEB_HEADERS)

        app.add_api_route(f"/web/{name}", serve, methods=["GET"], include_in_schema=False)

    for name, media_type in WEB_FILES.items():
        web_asset(name, media_type)

    @app.post("/web/session", status_code=status.HTTP_204_NO_CONTENT, include_in_schema=False)
    def web_sign_in(body: WebSignIn, request: Request) -> Response:
        if request.headers.get(CSRF_HEADER) != "1":
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Missing X-Readcast-Web header")
        if not token_ok(body.token.strip()):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "That isn't the server's token")
        response = Response(status_code=status.HTTP_204_NO_CONTENT)
        response.set_cookie(SESSION_COOKIE, session_value, max_age=settings.web_session_days * 86400,
                            httponly=True, secure=settings.web_cookie_secure, samesite="strict", path="/")
        return response

    @app.post("/web/signout", status_code=status.HTTP_204_NO_CONTENT, include_in_schema=False)
    def web_sign_out() -> Response:
        response = Response(status_code=status.HTTP_204_NO_CONTENT)
        response.delete_cookie(SESSION_COOKIE, path="/", httponly=True,
                               secure=settings.web_cookie_secure, samesite="strict")
        return response

    auth = [Depends(require_token)]

    @app.post("/api/articles", response_model=ArticleOut, dependencies=auth)
    def save_article(body: SaveRequest, response: Response) -> ArticleOut:
        # Plain text with no link: nothing to fetch or de-duplicate.
        if body.url is None:
            text = (body.text or "").strip()
            row = deps.db.create_article(url=None, url_key=None, title=body.title or first_line_title(text),
                                         source_type="text", status="fetching")
            save_captured(deps.articles_dir, row["id"], text=text)
            row = deps.db.update(row["id"], status="queued")
            worker.notify()
            response.status_code = status.HTTP_201_CREATED
            return ArticleOut.from_row(row)  # type: ignore[arg-type]

        url = str(body.url)
        key = normalize_url(url)
        captured = body.html is not None or body.text is not None
        source_type = "page" if body.html is not None else ("text" if body.text is not None else "url")
        existing = deps.db.get_by_url_key(key)
        if existing:
            if captured:
                # The phone sent the page itself (say, signed in past a paywall the server
                # hit). Replace what we had and process it again.
                if existing["status"] in IN_PROGRESS:
                    raise HTTPException(status.HTTP_409_CONFLICT, "That article is being processed; try again shortly.")
                save_captured(deps.articles_dir, existing["id"], html=body.html, text=body.text)
                fields = {"status": "queued", "error": None, "source_type": source_type}
                if body.title and existing["status"] == "failed":
                    fields["title"] = body.title
                existing = deps.db.update(existing["id"], **fields)
                worker.notify()
            elif existing["status"] == "failed":
                # Saving the same link again: retry it if it failed, otherwise return it.
                existing = deps.db.update(existing["id"], status="queued", error=None)
                worker.notify()
            response.status_code = status.HTTP_200_OK
            return ArticleOut.from_row(existing)  # type: ignore[arg-type]
        # Captured content is written before the row becomes 'queued', so the worker never
        # picks it up and fetches the link instead (it starts as 'fetching', which isn't claimed).
        row = deps.db.create_article(url=url, url_key=key, title=body.title, source_type=source_type,
                                     status="fetching" if captured else "queued")
        if captured:
            save_captured(deps.articles_dir, row["id"], html=body.html, text=body.text)
            row = deps.db.update(row["id"], status="queued")
        worker.notify()
        response.status_code = status.HTTP_201_CREATED
        return ArticleOut.from_row(row)  # type: ignore[arg-type]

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

    # ---- Discuss: chat about an article ----------------------------------------

    busy: set[str] = set()  # conversations with a reply in flight
    busy_lock = threading.Lock()

    def get_conversation(cid: str) -> dict:
        conv = deps.db.get_conversation(cid)
        if conv is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such conversation")
        return conv

    @app.get("/api/articles/{article_id}/conversations", response_model=list[ConversationOut],
             dependencies=auth)
    def list_conversations(article_id: str) -> list[ConversationOut]:
        get_row(article_id)
        return [ConversationOut(**c) for c in deps.db.list_conversations(article_id)]

    @app.get("/api/conversations/{cid}", response_model=ConversationDetail, dependencies=auth)
    def get_conversation_detail(cid: str) -> ConversationDetail:
        conv = get_conversation(cid)
        # Tool calls and their results are stored too (with empty text); people see only the turns.
        msgs = [message_out(m) for m in deps.db.messages(cid)
                if m["role"] in ("user", "assistant") and m["text"]]
        return ConversationDetail(**conv, messages=msgs)

    @app.delete("/api/conversations/{cid}", status_code=status.HTTP_204_NO_CONTENT, dependencies=auth)
    def delete_conversation(cid: str) -> Response:
        get_conversation(cid)
        deps.db.delete_conversation(cid)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    def require_chat() -> None:
        if deps.chatter is None or deps.chatter.name == "none":
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Discussion is turned off on this server.")

    def answer(article_id: str | None, body: ChatRequest, run) -> StreamingResponse:
        """Stream one Discuss turn as server-sent events and store it. `run(history, question)`
        yields the chatter's events; article_id None means the library conversation."""
        question = body.message.strip()
        if body.conversation_id:
            conv = get_conversation(body.conversation_id)
            if conv["article_id"] != article_id:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "No such conversation here")
        else:
            conv = deps.db.create_conversation(article_id, question[:80])
        cid = conv["id"]
        with busy_lock:
            if cid in busy:
                raise HTTPException(status.HTTP_409_CONFLICT, "Still answering the last question.")
            busy.add(cid)
        history = [{"role": m["role"], "content": json.loads(m["content_json"])} for m in deps.db.messages(cid)]

        def events():
            try:
                yield sse("conversation", {"id": cid, "title": conv["title"]})
                for ev in run(history, question):
                    if ev["type"] == "done":
                        turn = ev["turn"]
                        rows = [{"role": r["role"], "content_json": dumps(r["content"]), "voice": body.voice,
                                 "text": question if i == 0 else ""} for i, r in enumerate(turn.rows)]
                        rows[-1].update(text=turn.text, sources_json=dumps(turn.sources),
                                        usage_json=dumps(turn.usage))
                        deps.db.add_messages(cid, rows)
                        saved = [m for m in deps.db.messages(cid) if m["role"] == "assistant"][-1]
                        yield sse("done", {"message": message_out(saved).model_dump()})
                    else:
                        yield sse(ev["type"], {"text": ev["text"]})
            except ChatError as e:
                yield sse("error", {"message": str(e)})
            except Exception:  # noqa: BLE001 - report, don't kill the stream silently
                log.exception("chat failed (article %s)", article_id or "library")
                yield sse("error", {"message": "Something went wrong answering that."})
            finally:
                if not deps.db.messages(cid):  # a first question that failed leaves no empty thread
                    deps.db.delete_conversation(cid)
                with busy_lock:
                    busy.discard(cid)

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/articles/{article_id}/chat", dependencies=auth,
              responses={200: {"content": {"text/event-stream": {}}}})
    def chat(article_id: str, body: ChatRequest) -> StreamingResponse:
        """Server-sent events: `conversation` {id, title}, `status` {text}, `delta` {text},
        then `done` {message} with the saved answer, or `error` {message}."""
        row = get_row(article_id)
        require_chat()
        p = text_path(deps.articles_dir, article_id)
        if not p.exists():
            raise HTTPException(status.HTTP_409_CONFLICT, "The article text isn't ready yet.")
        text = p.read_text(encoding="utf-8")
        return answer(article_id, body, lambda history, question: deps.chatter.stream(
            article=row, text=text, history=history, question=question, voice=body.voice))

    # ---- The whole library: search, and Discuss across everything saved ---------

    @app.get("/api/search", response_model=SearchResults, dependencies=auth)
    def search(q: str = Query(min_length=1, max_length=300),
               limit: int = Query(default=20, ge=1, le=50)) -> SearchResults:
        """Full-text search over titles, summaries and article text, best match first."""
        hits = search_library(deps.db, q, limit=limit)
        return SearchResults(query=q, items=[
            SearchHit(article=ArticleOut.from_row(h), snippet=h.get("snippet") or "") for h in hits])

    @app.get("/api/library/conversations", response_model=list[ConversationOut], dependencies=auth)
    def list_library_conversations() -> list[ConversationOut]:
        return [ConversationOut(**c) for c in deps.db.list_conversations(None)]

    @app.post("/api/library/chat", dependencies=auth, responses={200: {"content": {"text/event-stream": {}}}})
    def library_chat(body: ChatRequest) -> StreamingResponse:
        """Discuss the whole library. Same events as an article's chat; the `done` message's
        sources carry article_id for saved items Claude drew on."""
        require_chat()
        tools = LibraryTools(deps.db, deps.articles_dir)
        return answer(None, body, lambda history, question: deps.chatter.stream_library(
            tools=tools, history=history, question=question, voice=body.voice))

    @app.post("/api/speak", dependencies=auth, responses={200: {"content": {"audio/wav": {}}}})
    def speak_text(body: SpeakRequest) -> Response:
        """Speak a short passage (a sentence or two of a chat reply) with the server's voice."""
        engine = deps.speech_engine or deps.engine
        text = speech_text(body.text).strip()
        if not text:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Nothing to speak.")
        with tempfile.TemporaryDirectory(prefix="readcast-speak-") as tmp:
            out = Path(tmp) / f"speech.{engine.ext}"
            try:
                engine.synthesize_chunk(text, out)
            except TTSError as e:
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e)) from e
            data = out.read_bytes()
        return Response(data, media_type=AUDIO_TYPES.get(engine.ext, "application/octet-stream"),
                        headers={"Cache-Control": "no-store"})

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
