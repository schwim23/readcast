from __future__ import annotations

from fastapi.testclient import TestClient

from readcast.config import Settings
from readcast.main import create_app
from readcast.summarize import SummaryError
from tests.conftest import TOKEN, FakeSummarizer

URL = "https://news.example.com/battery"


def drain(app) -> None:
    while app.state.worker.run_once():
        pass


def test_health_needs_no_token(app):
    with TestClient(app) as c:
        r = c.get("/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["commit"] == "unknown"


def test_health_reports_the_commit_it_was_built_from(settings, deps, monkeypatch):
    monkeypatch.setenv("READCAST_COMMIT", "abc1234")
    built = Settings(api_token=TOKEN, data_dir=settings.data_dir, worker_enabled=False,
                     summarizer="none", _env_file=None)
    with TestClient(create_app(built, deps)) as c:
        assert c.get("/health").json()["commit"] == "abc1234"


def test_api_rejects_missing_and_wrong_token(app):
    with TestClient(app) as c:
        assert c.get("/api/articles").status_code == 401
        r = c.get("/api/articles", headers={"Authorization": "Bearer nope"})
        assert r.status_code == 401


def test_save_then_process_end_to_end(client, app):
    r = client.post("/api/articles", json={"url": URL})
    assert r.status_code == 201
    art = r.json()
    assert art["status"] == "queued"

    drain(app)

    art = client.get(f"/api/articles/{art['id']}").json()
    assert art["status"] == "ready", art["error"]
    assert art["title"] == "A battery that charges in five minutes"
    assert art["site_name"] == "Example News"
    assert art["word_count"] > 100
    assert art["reading_minutes"] >= 1
    assert art["summary"].startswith("The gist.")
    assert art["audio_full"]["seconds"] > 0
    assert art["audio_summary"]["seconds"] > 0
    assert art["audio_full"]["url"] == f"/api/articles/{art['id']}/audio/full"

    text = client.get(f"/api/articles/{art['id']}/text")
    assert text.status_code == 200
    assert "Dr. Ana Ruiz" in text.text
    assert "Subscribe" not in text.text  # page chrome is gone

    audio = client.get(art["audio_full"]["url"])
    assert audio.status_code == 200
    assert audio.headers["content-type"] == "audio/mp4"
    assert int(audio.headers["content-length"]) == art["audio_full"]["bytes"]


def test_audio_supports_range_requests_for_streaming(client, app):
    art = client.post("/api/articles", json={"url": URL}).json()
    drain(app)
    r = client.get(f"/api/articles/{art['id']}/audio/full", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206
    assert len(r.content) == 100
    assert r.headers["content-range"].startswith("bytes 0-99/")


def test_spoken_article_starts_with_title_and_byline(client, app, deps):
    client.post("/api/articles", json={"url": URL})
    drain(app)
    spoken = " ".join(deps.engine.calls)
    assert spoken.startswith("Summary of A battery that charges in five minutes.")
    assert "A battery that charges in five minutes. By Jamie Chen from Example News." in spoken


def test_same_link_is_not_saved_twice(client):
    a = client.post("/api/articles", json={"url": URL + "?utm_source=twitter"})
    b = client.post("/api/articles", json={"url": URL + "/"})
    assert a.status_code == 201 and b.status_code == 200
    assert a.json()["id"] == b.json()["id"]
    assert client.get("/api/articles").json()["total"] == 1


def test_failed_fetch_marks_article_failed_and_retry_requeues(client, app):
    art = client.post("/api/articles", json={"url": "https://news.example.com/missing"}).json()
    drain(app)
    art = client.get(f"/api/articles/{art['id']}").json()
    assert art["status"] == "failed"
    assert "404" in art["error"]

    r = client.post(f"/api/articles/{art['id']}/retry")
    assert r.json()["status"] == "queued"


def test_summary_failure_still_produces_full_audio(client, app, deps):
    deps.summarizer = FakeSummarizer(error=SummaryError("Claude rejected the API key."))
    art = client.post("/api/articles", json={"url": URL}).json()
    drain(app)
    art = client.get(f"/api/articles/{art['id']}").json()
    assert art["status"] == "ready"
    assert art["summary"] is None
    assert art["summary_error"] == "Claude rejected the API key."
    assert art["audio_summary"] is None
    assert art["audio_full"] is not None


def test_patch_read_and_progress_and_unread_filter(client, app):
    art = client.post("/api/articles", json={"url": URL}).json()
    r = client.patch(f"/api/articles/{art['id']}", json={"is_read": True, "progress_seconds": 42.5})
    assert r.json()["is_read"] is True
    assert r.json()["progress_seconds"] == 42.5
    assert client.get("/api/articles?unread=true").json()["total"] == 0


def test_delete_removes_row_and_files(client, app, settings):
    art = client.post("/api/articles", json={"url": URL}).json()
    drain(app)
    folder = settings.articles_dir / art["id"]
    assert folder.is_dir()
    assert client.delete(f"/api/articles/{art['id']}").status_code == 204
    assert client.get(f"/api/articles/{art['id']}").status_code == 404
    assert not folder.exists()


class DeletingSummarizer(FakeSummarizer):
    """Deletes the article from the API while the worker is summarizing it."""

    def __init__(self, client):
        super().__init__()
        self.client = client
        self.article_id = None

    def summarize(self, *, title, site, text):
        assert self.client.delete(f"/api/articles/{self.article_id}").status_code == 204
        return super().summarize(title=title, site=site, text=text)


def test_delete_while_processing_leaves_no_files(client, app, deps, settings):
    summarizer = DeletingSummarizer(client)
    deps.summarizer = summarizer
    art = client.post("/api/articles", json={"url": URL}).json()
    summarizer.article_id = art["id"]
    drain(app)
    assert client.get(f"/api/articles/{art['id']}").status_code == 404
    assert not (settings.articles_dir / art["id"]).exists()
    assert deps.engine.calls == []  # stopped before rendering any audio


class DeletingEngine:
    """Deletes the article during the last render, after every check has passed."""

    name = "fake"
    ext = "wav"

    def __init__(self, inner, client):
        self.inner, self.client, self.article_id, self.renders = inner, client, None, 0

    def synthesize_chunk(self, text, out_path):
        self.renders += 1
        if self.renders == 1:
            self.client.delete(f"/api/articles/{self.article_id}")
        self.inner.synthesize_chunk(text, out_path)


def test_delete_during_render_leaves_no_files(client, app, deps, settings):
    engine = DeletingEngine(deps.engine, client)
    deps.engine = engine
    art = client.post("/api/articles", json={"url": URL}).json()
    engine.article_id = art["id"]
    drain(app)
    assert engine.renders > 0
    assert not (settings.articles_dir / art["id"]).exists()


def test_rejects_non_http_links(client):
    assert client.post("/api/articles", json={"url": "ftp://example.com/x"}).status_code == 422
    assert client.post("/api/articles", json={"url": "not a url"}).status_code == 422


def test_bad_audio_kind_is_404(client):
    art = client.post("/api/articles", json={"url": URL}).json()
    assert client.get(f"/api/articles/{art['id']}/audio/../../etc").status_code == 404
    assert client.get(f"/api/articles/{art['id']}/audio/podcast").status_code == 404


def test_favicons_served_without_auth(client):
    for path, kind in [("/favicon.ico", "image/x-icon"), ("/favicon.svg", "image/svg+xml"),
                       ("/apple-touch-icon.png", "image/png")]:
        r = client.get(path)
        assert r.status_code == 200, path
        assert r.headers["content-type"].startswith(kind)
        assert len(r.content) > 100


# ---------- web client ----------

WEB = {"X-Readcast-Web": "1"}


def web_client(app) -> TestClient:
    # base_url https so the Secure session cookie is sent back, as it is behind tailscale serve.
    return TestClient(app, base_url="https://testserver")


def test_web_page_and_assets_need_no_token_and_carry_a_strict_csp(app):
    with web_client(app) as c:
        page = c.get("/")
        assert page.status_code == 200
        assert page.headers["content-type"].startswith("text/html")
        assert "/web/app.js" in page.text
        csp = page.headers["content-security-policy"]
        assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
        assert c.get("/web/app.js").headers["content-type"].startswith("text/javascript")
        assert c.get("/web/app.css").status_code == 200
        assert c.get("/web/../main.py").status_code == 404
        assert c.get("/app", follow_redirects=False).headers["location"] == "/"


def test_web_sign_in_rejects_wrong_token_and_missing_header(app):
    with web_client(app) as c:
        assert c.post("/web/session", json={"token": "nope"}, headers=WEB).status_code == 401
        assert c.post("/web/session", json={"token": TOKEN}).status_code == 403
        assert "readcast_session" not in c.cookies
        assert c.get("/api/articles").status_code == 401


def test_web_session_cookie_unlocks_the_api_without_holding_the_token(app):
    with web_client(app) as c:
        r = c.post("/web/session", json={"token": f"  {TOKEN}\n"}, headers=WEB)
        assert r.status_code == 204
        set_cookie = r.headers["set-cookie"].lower()
        assert "httponly" in set_cookie and "secure" in set_cookie and "samesite=strict" in set_cookie
        assert TOKEN not in r.headers["set-cookie"]
        assert c.get("/api/articles").status_code == 200


def test_web_session_needs_csrf_header_to_change_anything(app):
    with web_client(app) as c:
        c.post("/web/session", json={"token": TOKEN}, headers=WEB)
        assert c.post("/api/articles", json={"url": URL}).status_code == 403
        r = c.post("/api/articles", json={"url": URL}, headers=WEB)
        assert r.status_code == 201
        aid = r.json()["id"]
        assert c.patch(f"/api/articles/{aid}", json={"is_read": True}).status_code == 403
        assert c.delete(f"/api/articles/{aid}").status_code == 403
        assert c.patch(f"/api/articles/{aid}", json={"is_read": True}, headers=WEB).json()["is_read"] is True


def test_web_session_plays_audio_with_range_and_reads_text(app):
    with web_client(app) as c:
        c.post("/web/session", json={"token": TOKEN}, headers=WEB)
        aid = c.post("/api/articles", json={"url": URL}, headers=WEB).json()["id"]
        drain(app)
        art = c.get(f"/api/articles/{aid}").json()
        assert "Dr. Ana Ruiz" in c.get(f"/api/articles/{aid}/text").text
        part = c.get(art["audio_full"]["url"], headers={"Range": "bytes=0-99"})
        assert part.status_code == 206
        assert len(part.content) == 100


def test_forged_or_stale_cookie_and_sign_out(app):
    with web_client(app) as c:
        c.cookies.set("readcast_session", "0" * 64, domain="testserver")
        assert c.get("/api/articles").status_code == 401
    with web_client(app) as c:
        c.post("/web/session", json={"token": TOKEN}, headers=WEB)
        assert c.get("/api/articles").status_code == 200
        c.post("/web/signout", headers=WEB)
        assert c.get("/api/articles").status_code == 401


def test_bearer_token_still_wins_and_a_wrong_one_is_not_rescued_by_the_cookie(app):
    with web_client(app) as c:
        c.post("/web/session", json={"token": TOKEN}, headers=WEB)
        assert c.get("/api/articles", headers={"Authorization": "Bearer nope"}).status_code == 401
        assert c.post("/api/articles", json={"url": URL},
                      headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 201


# ---------- Discuss (chat) ----------

def parse_sse(body: str) -> list[tuple[str, dict]]:
    import json as _json
    out = []
    for block in body.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], _json.loads(lines["data"])))
    return out


def ready_article(client, app) -> str:
    aid = client.post("/api/articles", json={"url": URL}).json()["id"]
    drain(app)
    return aid


def test_chat_streams_saves_and_continues_a_conversation(client, app, deps):
    aid = ready_article(client, app)
    r = client.post(f"/api/articles/{aid}/chat", json={"message": "How fast does it charge?"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(r.text)
    kinds = [k for k, _ in events]
    assert kinds[0] == "conversation" and "status" in kinds and "delta" in kinds and kinds[-1] == "done"
    cid = events[0][1]["id"]
    done = events[-1][1]["message"]
    assert done["role"] == "assistant" and done["text"].startswith("The article says")
    assert done["sources"] == [{"url": "https://example.org/x", "title": "Example", "article_id": None}]
    call = deps.chatter.calls[0]
    assert "Dr. Ana Ruiz" in call["text"] and call["article"]["id"] == aid and call["history"] == []

    # Follow-up: the stored history is replayed exactly, including the voice note.
    r = client.post(f"/api/articles/{aid}/chat", json={"message": "Say it out loud", "conversation_id": cid,
                                                        "voice": True})
    assert parse_sse(r.text)[-1][0] == "done"
    hist = deps.chatter.calls[1]["history"]
    assert [m["role"] for m in hist] == ["user", "assistant"]
    assert hist[0]["content"] == "How fast does it charge?"
    assert deps.chatter.calls[1]["voice"] is True

    convs = client.get(f"/api/articles/{aid}/conversations").json()
    assert len(convs) == 1 and convs[0]["message_count"] == 4 and convs[0]["title"] == "How fast does it charge?"
    detail = client.get(f"/api/conversations/{cid}").json()
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant", "user", "assistant"]  # no system notes
    assert detail["messages"][2]["voice"] is True


def test_chat_error_is_reported_and_leaves_no_empty_conversation(client, app, deps):
    from tests.conftest import FakeChatter

    aid = ready_article(client, app)
    deps.chatter = FakeChatter(error="Claude declined to answer that.")
    events = parse_sse(client.post(f"/api/articles/{aid}/chat", json={"message": "hi"}).text)
    assert events[-1] == ("error", {"message": "Claude declined to answer that."})
    assert client.get(f"/api/articles/{aid}/conversations").json() == []


def test_chat_guards(client, app, deps):
    r = client.post("/api/articles", json={"url": URL})
    aid = r.json()["id"]
    assert client.post(f"/api/articles/{aid}/chat", json={"message": "hi"}).status_code == 409  # no text yet
    drain(app)
    assert client.post(f"/api/articles/{aid}/chat", json={"message": ""}).status_code == 422
    assert client.post(f"/api/articles/{aid}/chat", json={"message": "hi", "conversation_id": "nope"}).status_code == 404
    assert client.post("/api/articles/nope/chat", json={"message": "hi"}).status_code == 404


def test_deleting_article_or_conversation_removes_the_discussion(client, app):
    aid = ready_article(client, app)
    cid = parse_sse(client.post(f"/api/articles/{aid}/chat", json={"message": "hi"}).text)[0][1]["id"]
    assert client.delete(f"/api/conversations/{cid}").status_code == 204
    assert client.get(f"/api/conversations/{cid}").status_code == 404
    cid = parse_sse(client.post(f"/api/articles/{aid}/chat", json={"message": "hi"}).text)[0][1]["id"]
    client.delete(f"/api/articles/{aid}")
    assert client.get(f"/api/conversations/{cid}").status_code == 404


def test_speak_returns_audio_with_the_speech_engine(client, deps):
    r = client.post("/api/speak", json={"text": "**Hello** there, see https://example.com."})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert r.content[:4] == b"RIFF"
    assert "https" not in deps.speech_engine.calls[-1] and "**" not in deps.speech_engine.calls[-1]
    assert client.post("/api/speak", json={"text": ""}).status_code == 422


def test_chat_works_from_the_web_session(app):
    with web_client(app) as c:
        c.post("/web/session", json={"token": TOKEN}, headers=WEB)
        aid = c.post("/api/articles", json={"url": URL}, headers=WEB).json()["id"]
        drain(app)
        assert c.post(f"/api/articles/{aid}/chat", json={"message": "hi"}).status_code == 403  # CSRF header
        assert parse_sse(c.post(f"/api/articles/{aid}/chat", json={"message": "hi"}, headers=WEB).text)[-1][0] == "done"


# ---------- captured pages and text ----------

def test_save_captured_page_extracts_it_without_fetching(client, app, deps, article_html):
    deps.fetcher = None  # would crash if the server tried to fetch
    r = client.post("/api/articles", json={"url": "https://paywalled.example.com/story?utm_source=x",
                                            "html": article_html})
    assert r.status_code == 201 and r.json()["source_type"] == "page"
    drain(app)
    art = client.get(f"/api/articles/{r.json()['id']}").json()
    assert art["status"] == "ready", art["error"]
    assert art["title"] == "A battery that charges in five minutes"
    assert "Dr. Ana Ruiz" in client.get(f"/api/articles/{art['id']}/text").text
    # Retry re-extracts the captured page; it still never fetches.
    client.post(f"/api/articles/{art['id']}/retry")
    drain(app)
    assert client.get(f"/api/articles/{art['id']}").json()["status"] == "ready"


def test_captured_page_replaces_a_paywall_teaser(client, app, deps, article_html):
    from tests.conftest import FakeFetcher

    teaser = "<html><head><title>Story</title></head><body><article><p>" + "Subscribe to keep reading this story. " * 3 + "</p></article></body></html>"
    deps.fetcher = FakeFetcher({"https://paper.example.com/story": teaser})
    aid = client.post("/api/articles", json={"url": "https://paper.example.com/story"}).json()["id"]
    drain(app)
    assert client.get(f"/api/articles/{aid}").json()["status"] == "failed"  # too little text
    r = client.post("/api/articles", json={"url": "https://paper.example.com/story", "html": article_html})
    assert r.status_code == 200 and r.json()["id"] == aid and r.json()["status"] == "queued"
    drain(app)
    art = client.get(f"/api/articles/{aid}").json()
    assert art["status"] == "ready" and art["source_type"] == "page"


def test_save_plain_text_note(client, app, deps):
    deps.fetcher = None
    note = "Weekly AI roundup\n\n" + "Labs shipped new agents this week and markets cheered the news. " * 8
    r = client.post("/api/articles", json={"text": note})
    assert r.status_code == 201
    art = r.json()
    assert art["source_type"] == "text" and art["url"] is None and art["title"] == "Weekly AI roundup"
    drain(app)
    art = client.get(f"/api/articles/{art['id']}").json()
    assert art["status"] == "ready", art["error"]
    assert art["audio_full"]["seconds"] > 0 and art["summary"]
    # Two identical notes are two articles (no link to de-duplicate on).
    assert client.post("/api/articles", json={"text": note}).json()["id"] != art["id"]


def test_save_request_validation(client):
    assert client.post("/api/articles", json={}).status_code == 422
    assert client.post("/api/articles", json={"text": "   "}).status_code == 422
    assert client.post("/api/articles", json={"html": "<p>x</p>"}).status_code == 422
    assert client.post("/api/articles", json={"url": URL, "html": "<p>x</p>", "text": "x"}).status_code == 422
    r = client.post("/api/articles", json={"text": "too short"})
    assert r.status_code == 201
