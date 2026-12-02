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
