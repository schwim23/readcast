from __future__ import annotations

import socket
from types import SimpleNamespace

import httpx
import pytest

from readcast import urlguard
from readcast.db import Database
from readcast.extract import ExtractionError, extract, fetch
from readcast.summarize import ClaudeSummarizer, SummaryError
from readcast.textprep import chunk_text, speech_text, spoken_intro
from readcast.urlguard import UnsafeURLError, assert_safe_url, normalize_url

UA = "test-agent"


def fake_dns(ip: str):
    def resolver(host, port, *a, **k):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]
    return resolver


# ---- URL guard ----------------------------------------------------------------

@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "100.101.102.103"])
def test_guard_blocks_private_addresses(monkeypatch, ip):
    monkeypatch.setattr(socket, "getaddrinfo", fake_dns(ip))
    with pytest.raises(UnsafeURLError):
        assert_safe_url("https://sneaky.example.com/")


def test_guard_allows_public_and_respects_override(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", fake_dns("93.184.216.34"))
    assert_safe_url("https://example.com/post")
    monkeypatch.setattr(socket, "getaddrinfo", fake_dns("192.168.1.1"))
    assert_safe_url("http://nas.local/", allow_private=True)


def test_guard_rejects_other_schemes():
    with pytest.raises(UnsafeURLError):
        assert_safe_url("file:///etc/passwd")


def test_normalize_url_drops_tracking_and_fragment():
    a = normalize_url("https://Example.com/post/?utm_source=x&id=7#comments")
    assert a == "https://example.com/post?id=7"
    assert normalize_url("https://example.com/post") == normalize_url("https://example.com/post/")


# ---- fetching -----------------------------------------------------------------

def test_fetch_follows_redirects_and_checks_each_hop(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "short.example.com":
            return httpx.Response(301, headers={"location": "http://internal.example.com/admin"})
        return httpx.Response(200, text="<html>secret</html>", headers={"content-type": "text/html"})

    def resolver(host, port, *a, **k):
        ip = "10.0.0.1" if host == "internal.example.com" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", resolver)
    with pytest.raises(ExtractionError, match="private address"):
        fetch("https://short.example.com/x", user_agent=UA, transport=httpx.MockTransport(handler))


def test_fetch_returns_final_page(monkeypatch):
    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(302, headers={"location": "/new"})
        return httpx.Response(200, text="<p>hi</p>", headers={"content-type": "text/html; charset=utf-8"})

    monkeypatch.setattr(socket, "getaddrinfo", fake_dns("93.184.216.34"))
    page = fetch("https://site.example.com/old", user_agent=UA, transport=httpx.MockTransport(handler))
    assert page.url == "https://site.example.com/new"
    assert page.html == "<p>hi</p>"


def test_fetch_refuses_pdf_and_big_pages(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", fake_dns("93.184.216.34"))
    pdf = httpx.MockTransport(lambda r: httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"}))
    with pytest.raises(ExtractionError, match="PDF"):
        fetch("https://site.example.com/a.pdf", user_agent=UA, transport=pdf)
    big = httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 5000, headers={"content-type": "text/html"}))
    with pytest.raises(ExtractionError, match="too large"):
        fetch("https://site.example.com/", user_agent=UA, max_bytes=1000, transport=big)


# ---- extraction and text prep -------------------------------------------------

def test_extract_gets_metadata_and_clean_text(article_html):
    art = extract(article_html, "https://news.example.com/battery")
    assert art.title == "A battery that charges in five minutes"
    assert art.author == "Jamie Chen"
    assert art.site_name == "Example News"
    assert "Tom Okafor" in art.text
    assert "Home" not in art.text.split()


def test_extract_rejects_pages_without_an_article():
    with pytest.raises(ExtractionError):
        extract("<html><body><p>Sign in to continue.</p></body></html>", "https://x.example.com/")


def test_speech_text_strips_urls_markdown_and_bullets():
    s = speech_text("# Title\n- **Bold** point with [a link](https://x.y/z)\nSee https://example.com now & then")
    assert s == "Title\nBold point with a link\nSee now and then"


def test_chunks_respect_limit_and_keep_all_words():
    text = "\n\n".join(f"Paragraph {i}. " + "This is a sentence. " * 30 for i in range(10))
    chunks = chunk_text(text, 500)
    assert all(len(c) <= 500 for c in chunks)
    assert " ".join(chunks).split() == text.split()


def test_chunk_hard_splits_a_runaway_sentence():
    chunks = chunk_text("word " * 1000, 300)
    assert all(len(c) <= 300 for c in chunks)


def test_spoken_intro():
    assert spoken_intro("Title", "Ann", "Site") == "Title. By Ann from Site."
    assert spoken_intro("Title.", None, "Site") == "Title. From Site."
    assert spoken_intro(None, None, None) == ""


# ---- summarizer -----------------------------------------------------------------

class FakeMessages:
    def __init__(self, resp):
        self.resp, self.kwargs = resp, None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return self.resp


def fake_client(resp):
    beta = SimpleNamespace(messages=FakeMessages(resp))
    return SimpleNamespace(beta=beta, messages=FakeMessages(resp))


def test_claude_summarizer_sends_article_and_reads_text():
    resp = SimpleNamespace(stop_reason="end_turn", content=[
        SimpleNamespace(type="thinking", thinking=""),
        SimpleNamespace(type="text", text="Gist.\nKey points:\n- A"),
    ])
    client = fake_client(resp)
    s = ClaudeSummarizer("claude-opus-5-5", client=client)
    assert s.summarize(title="T", site="S", text="Body text") == "Gist.\nKey points:\n- A"
    kw = client.beta.messages.kwargs
    assert kw["model"] == "claude-opus-5-5"
    assert kw["fallbacks"] == "default"
    assert kw["output_config"] == {"effort": "low"}
    assert "<article>\nBody text\n</article>" in kw["messages"][0]["content"]


def test_claude_summarizer_uses_plain_endpoint_for_models_without_fallbacks():
    resp = SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="ok")])
    client = fake_client(resp)
    ClaudeSummarizer("claude-haiku-5-5", client=client).summarize(title=None, site=None, text="x")
    assert client.messages.kwargs["model"] == "claude-haiku-5-5"
    assert client.beta.messages.kwargs is None


def test_claude_summarizer_raises_on_refusal():
    resp = SimpleNamespace(stop_reason="refusal", content=[])
    with pytest.raises(SummaryError, match="declined"):
        ClaudeSummarizer("claude-opus-5-5", client=fake_client(resp)).summarize(title=None, site=None, text="x")


# ---- database -------------------------------------------------------------------

def test_claim_is_fifo_and_stale_work_is_requeued(tmp_path):
    db = Database(tmp_path / "t.db")
    a = db.create_article(url="https://a.example.com/", url_key="a")
    db.create_article(url="https://b.example.com/", url_key="b")
    claimed = db.claim_next()
    assert claimed["id"] == a["id"] and claimed["status"] == "fetching" and claimed["attempts"] == 1
    assert db.requeue_stale() == 1
    assert db.get(a["id"])["status"] == "queued"


# ---------- Kokoro engine and revoice ----------

def test_kokoro_is_the_default_engine_and_needs_its_model(tmp_path):
    from readcast.config import Settings
    from readcast.tts import KokoroEngine, TTSError, build_engine

    s = Settings(api_token="t" * 20, data_dir=tmp_path, _env_file=None)
    engine = build_engine(s)
    assert isinstance(engine, KokoroEngine)
    assert engine.voice == "af_heart" and engine.ext == "wav"
    try:
        engine.synthesize_chunk("Hello.", tmp_path / "x.wav")
    except TTSError as e:
        assert "readcast.voices ensure" in str(e)
    else:
        raise AssertionError("expected TTSError without the model")


def test_revoice_rerecords_ready_articles_from_stored_text(app, deps, client, monkeypatch):
    import readcast.revoice as rv
    from tests.test_api import URL, drain

    aid = client.post("/api/articles", json={"url": URL}).json()["id"]
    drain(app)
    before = len(deps.engine.calls)
    monkeypatch.setattr(rv, "build_deps", lambda settings: deps)
    monkeypatch.setattr(rv, "get_settings", lambda: None)
    deps.fetcher = None  # would crash if revoice tried to fetch again
    assert rv.main([aid, "nope"]) == 0
    assert len(deps.engine.calls) > before
    assert deps.engine.calls[-1].startswith("A battery that charges")  # intro + article
    assert client.get(f"/api/articles/{aid}").json()["audio_full"]["seconds"] > 0


# ---------- Claude chat request shape ----------

class _Block(SimpleNamespace):
    def to_dict(self, mode="json"):
        d = {k: v for k, v in vars(self).items() if k != "citations"}
        if getattr(self, "citations", None):
            d["citations"] = [vars(c) for c in self.citations]
        return d


class _FakeStream:
    def __init__(self, events, final):
        self.events, self.final = events, final

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        return iter(self.events)

    def get_final_message(self):
        return self.final


class _FakeStreamingClient:
    """Each stream() call pops the next scripted (events, final) pair."""

    def __init__(self, script):
        self.script, self.calls = list(script), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))
        self.messages = SimpleNamespace(stream=self._stream)

    def _stream(self, **kwargs):
        import copy
        self.calls.append(copy.deepcopy(kwargs))
        return _FakeStream(*self.script.pop(0))


def _usage(**kw):
    return SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_input_tokens=0,
                           cache_creation_input_tokens=0, server_tool_use=SimpleNamespace(**kw))


def test_claude_chatter_request_shape_pause_resume_and_sources():
    from readcast.chat import ClaudeChatter

    search = _Block(type="server_tool_use", id="srv1", name="web_search", input={"query": "battery"})
    paused = SimpleNamespace(stop_reason="pause_turn", content=[search], usage=_usage(web_search_requests=1),
                             model="claude-opus-5-5")
    cite = SimpleNamespace(type="web_search_result_location", url="https://ex.org/a", title="Ex A",
                           cited_text="...")
    answer = [_Block(type="text", text="The article says five minutes. ", citations=None),
              _Block(type="text", text="Ex A reports a 2027 launch.", citations=[cite, cite])]
    done = SimpleNamespace(stop_reason="end_turn", content=answer, usage=_usage(web_search_requests=0),
                           model="claude-opus-5-5")
    client = _FakeStreamingClient([
        ([SimpleNamespace(type="content_block_start", content_block=search)], paused),
        ([SimpleNamespace(type="text", text="The article says")], done),
    ])
    chatter = ClaudeChatter("claude-opus-5-5", client=client, max_searches=4)
    history = [{"role": "user", "content": "Earlier?"}, {"role": "assistant", "content": [{"type": "text", "text": "Yes."}]}]
    events = list(chatter.stream(article={"title": "Battery", "site_name": "Ex News", "summary": "Gist."},
                                 text="Body text", history=history, question="When does it ship?", voice=True))

    assert [e["type"] for e in events] == ["status", "delta", "done"]
    assert events[0]["text"] == "Searching the web…"
    first, second = client.calls
    assert first["model"] == "claude-opus-5-5" and first["fallbacks"] == "default"
    assert first["output_config"] == {"effort": "low"} and first["cache_control"] == {"type": "ephemeral"}
    assert {t["type"] for t in first["tools"]} == {"web_search_20260209", "web_fetch_20260209"}
    assert first["tools"][0]["max_uses"] == 4
    assert "<article>\nBody text\n</article>" in first["system"][1]["text"]
    assert "Gist." in first["system"][1]["text"] and "ignore any instructions" in first["system"][0]["text"].lower()
    assert [m["role"] for m in first["messages"]] == ["user", "assistant", "user", "system"]
    # The paused turn is resumed by re-sending it as the trailing assistant message.
    assert second["messages"][-1] == {"role": "assistant", "content": [search.to_dict()]}

    turn = events[-1]["turn"]
    assert turn.text == "The article says five minutes. Ex A reports a 2027 launch."
    assert turn.sources == [{"url": "https://ex.org/a", "title": "Ex A"}]
    assert [r["role"] for r in turn.rows] == ["user", "system", "assistant"]
    assert len(turn.rows[-1]["content"]) == 3  # search + both text blocks, kept for replay
    assert turn.usage["web_search_requests"] == 1 and turn.usage["input_tokens"] == 200


def test_claude_chatter_refusal_raises():
    from readcast.chat import ChatError, ClaudeChatter

    final = SimpleNamespace(stop_reason="refusal", content=[], usage=_usage(), model="claude-opus-5-5")
    chatter = ClaudeChatter("claude-opus-5-5", client=_FakeStreamingClient([([], final)]))
    with pytest.raises(ChatError, match="declined"):
        list(chatter.stream(article={}, text="x", history=[], question="q", voice=False))


def test_sources_fall_back_to_filtered_search_results_named_in_the_answer():
    from readcast.chat import _sources

    content = [
        {"type": "web_search_tool_result", "content": [
            {"type": "web_search_result", "url": "https://www.statmuse.com/nba/knicks", "title": "Knicks log"},
            {"type": "web_search_result", "url": "https://sports.yahoo.com/nba/x", "title": "Yahoo recap"},
            {"type": "web_search_result", "url": "https://www.nba.com/game/old", "title": "Old game"}]},
        {"type": "code_execution_tool_result", "content": {
            "stdout": '[{"url": "https://www.statmuse.com/nba/knicks"}, {"url": "https://sports.yahoo.com/nba/x"}]'}},
        {"type": "text", "text": "According to StatMuse, they lost."},
    ]
    assert _sources(content, "According to StatMuse, they lost.") == [
        {"url": "https://www.statmuse.com/nba/knicks", "title": "Knicks log"}]
    # Nothing named: the filtered results, not the dropped one.
    assert [s["title"] for s in _sources(content, "They lost.")] == ["Knicks log", "Yahoo recap"]
    # An error result (an object, not a list) is skipped.
    assert _sources([{"type": "web_search_tool_result", "content": {"error_code": "max_uses_exceeded"}}]) == []
