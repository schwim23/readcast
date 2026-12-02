from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from readcast.config import Settings
from readcast.extract import ExtractionError, FetchedPage
from readcast.main import build_deps, create_app

FIXTURES = Path(__file__).parent / "fixtures"
TOKEN = "test-token-0123456789abcdef"


class FakeEngine:
    """Writes a short tone per chunk: real WAV files, so ffmpeg runs for real."""

    name = "fake"
    ext = "wav"

    def __init__(self):
        self.calls: list[str] = []

    def synthesize_chunk(self, text: str, out_path: Path) -> None:
        self.calls.append(text)
        rate, secs = 16000, 0.2 + len(text) / 2000
        frames = b"".join(
            struct.pack("<h", int(3000 * math.sin(2 * math.pi * 440 * i / rate)))
            for i in range(int(rate * secs))
        )
        with wave.open(str(out_path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(frames)


class FakeSummarizer:
    name = "fake"

    def __init__(self, result: str | None = "The gist.\nKey points:\n- One\n- Two", error: Exception | None = None):
        self.result, self.error = result, error

    def summarize(self, *, title, site, text):
        if self.error:
            raise self.error
        return self.result


class FakeFetcher:
    def __init__(self, pages: dict[str, str] | None = None):
        self.pages = pages or {}

    def __call__(self, url: str) -> FetchedPage:
        if url not in self.pages:
            raise ExtractionError("The site answered HTTP 404.")
        return FetchedPage(url=url, html=self.pages[url], content_type="text/html")


@pytest.fixture
def article_html() -> str:
    return (FIXTURES / "article.html").read_text()


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(api_token=TOKEN, data_dir=tmp_path / "data", worker_enabled=False, summarizer="none",
                    _env_file=None)


@pytest.fixture
def deps(settings, article_html):
    d = build_deps(settings)
    d.engine = FakeEngine()
    d.summarizer = FakeSummarizer()
    d.fetcher = FakeFetcher({"https://news.example.com/battery": article_html})
    return d


@pytest.fixture
def app(settings, deps):
    return create_app(settings, deps)


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        c.headers["Authorization"] = f"Bearer {TOKEN}"
        yield c
