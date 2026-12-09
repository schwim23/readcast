from __future__ import annotations

import socket
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from readcast.config import Settings
from readcast.main import create_app
from readcast.mikecast import (
    ImportResult,
    MikeCastError,
    MikeCastScheduler,
    NotPublished,
    briefing_text,
    fetch_json,
    import_issue,
)
from tests.conftest import TOKEN
from tests.test_api import drain, parse_sse

DAY = date(2026, 12, 8)
BASE = "https://mikecast.example.com"
LINK = 'style="color:#81d4fa;"'

BRIEFING = f"""<!DOCTYPE html><html><head><style>h2 {{ color: orange; }}</style></head><body>
<div><h1>🎙️ MikeCast</h1>
<p>Daily Briefing — December 08, 2026</p></div>
<h2>EXECUTIVE SUMMARY</h2>
<p>Chip makers rallied after a strong earnings report, and a new battery design promised
five-minute charging for phones. <a href="https://news.example.com/a" {LINK}>Example News</a></p>
<h2>AI &amp; TECH</h2>
<p>A lab released an open model that runs on a laptop, with results close to much larger
systems on coding benchmarks. <a href="https://tech.example.com/b" {LINK}>Tech Daily</a></p>
<h2>WHAT TO WATCH</h2>
<ul><li>Watch the central bank decision on Thursday. - Follow the playoff race this weekend.</li></ul>
<div><p>MikeCast Daily Briefing • Generated December 08, 2026<br>Sources: many</p></div>
</body></html>"""

ISSUE = {"date": DAY.isoformat(), "date_display": "December 08, 2026", "episode_num": 289,
         "html_briefing": BRIEFING}


class FakeIssues:
    def __init__(self, issues: dict[str, dict] | None = None):
        self.issues = issues if issues is not None else {f"{BASE}/data/{DAY}.json": ISSUE}
        self.calls: list[str] = []

    def __call__(self, url: str) -> dict:
        self.calls.append(url)
        if url not in self.issues:
            raise NotPublished(url)
        return self.issues[url]


def test_briefing_text_keeps_sections_and_drops_chrome():
    text = briefing_text(BRIEFING)
    assert text.startswith("EXECUTIVE SUMMARY")
    assert "AI & TECH" in text
    assert "five-minute charging for phones." in text
    assert "Example News" not in text and "Tech Daily" not in text  # trailing source links
    assert "Daily Briefing" not in text and "🎙️" not in text and "color" not in text
    assert "- Watch the central bank decision on Thursday.\n- Follow the playoff race this weekend." in text


def test_import_saves_a_newsletter_that_gets_summary_audio_and_discuss(client, app, deps):
    fetch = FakeIssues()
    result = import_issue(deps.db, deps.articles_dir, DAY, base_url=BASE, fetch=fetch)
    assert result.status == "imported"
    art = result.article
    assert art["status"] == "queued" and art["source_type"] == "newsletter"
    assert art["url"] == f"{BASE}/?date=2026-12-08"
    assert art["title"] == "MikeCast Daily Briefing, December 08, 2026"

    drain(app)
    art = client.get(f"/api/articles/{art['id']}").json()
    assert art["status"] == "ready", art["error"]
    assert art["site_name"] == "MikeCast" and art["published_at"] == "2026-12-08"
    assert art["title"] == "MikeCast Daily Briefing, December 08, 2026"
    assert art["summary"] and art["audio_full"]["seconds"] > 0 and art["audio_summary"]["seconds"] > 0
    assert "open model that runs on a laptop" in client.get(f"/api/articles/{art['id']}/text").text

    events = parse_sse(client.post(f"/api/articles/{art['id']}/chat", json={"message": "What's the AI news?"}).text)
    assert events[-1][0] == "done"
    assert "open model that runs on a laptop" in deps.chatter.calls[0]["text"]


def test_import_is_once_per_day(deps):
    fetch = FakeIssues()
    first = import_issue(deps.db, deps.articles_dir, DAY, base_url=BASE, fetch=fetch)
    again = import_issue(deps.db, deps.articles_dir, DAY, base_url=BASE, fetch=fetch)
    assert again.status == "exists" and again.article["id"] == first.article["id"]
    assert len(fetch.calls) == 1
    assert deps.db.list()[1] == 1


def test_import_rejects_missing_or_mismatched_issues(deps):
    with pytest.raises(NotPublished):
        import_issue(deps.db, deps.articles_dir, date(2026, 12, 9), base_url=BASE, fetch=FakeIssues())
    wrong = FakeIssues({f"{BASE}/data/{DAY}.json": {**ISSUE, "date": "2026-12-07"}})
    with pytest.raises(MikeCastError, match="2026-12-07"):
        import_issue(deps.db, deps.articles_dir, DAY, base_url=BASE, fetch=wrong)
    empty = FakeIssues({f"{BASE}/data/{DAY}.json": {**ISSUE, "html_briefing": ""}})
    with pytest.raises(MikeCastError, match="no briefing"):
        import_issue(deps.db, deps.articles_dir, DAY, base_url=BASE, fetch=empty)
    assert deps.db.list()[1] == 0


def test_fetch_json(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo",
                        lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/data/2026-12-08.json":
            return httpx.Response(200, json=ISSUE)
        if request.url.path == "/data/bad.json":
            return httpx.Response(200, text="<html>")
        return httpx.Response(403)  # S3 answers 403 for a missing key

    t = httpx.MockTransport(handler)
    assert fetch_json(f"{BASE}/data/2026-12-08.json", transport=t)["episode_num"] == 289
    with pytest.raises(NotPublished):
        fetch_json(f"{BASE}/data/2026-12-09.json", transport=t)
    with pytest.raises(MikeCastError, match="JSON"):
        fetch_json(f"{BASE}/data/bad.json", transport=t)
    with pytest.raises(MikeCastError, match="private"):
        monkeypatch.setattr(socket, "getaddrinfo",
                            lambda host, port, *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))])
        fetch_json(f"{BASE}/data/2026-12-08.json", transport=t)


def test_scheduler_imports_once_a_day_inside_its_window():
    ny = ZoneInfo("America/New_York")
    now = [datetime(2026, 12, 8, 7, 0, tzinfo=ny)]
    calls: list[date] = []
    outcomes = [NotPublished("not yet"), ImportResult("imported", {})]

    def importer(day):
        calls.append(day)
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    s = MikeCastScheduler(importer, at=time(7, 30), tz="America/New_York", window=timedelta(hours=4),
                          retry=timedelta(minutes=15), clock=lambda: now[0])

    def at(h, m, day=8):
        now[0] = datetime(2026, 12, day, h, m, tzinfo=ny)
        return s.tick()

    assert s.tick() is None                 # 7:00, too early
    assert at(7, 30) == "waiting"           # not published yet
    assert at(7, 40) is None                # waits out the retry interval
    assert at(7, 46) == "imported"
    assert at(9, 0) is None                 # done for today
    assert calls == [DAY, DAY]
    assert at(11, 31, day=9) is None        # next day, window closed (7:30 + 4h)


def test_scheduler_uses_new_york_time_not_utc():
    calls = []
    s = MikeCastScheduler(lambda day: calls.append(day) or ImportResult("imported", {}), at=time(7, 30),
                          tz="America/New_York",
                          clock=lambda: datetime(2026, 12, 8, 12, 35, tzinfo=ZoneInfo("UTC")))  # 7:35 AM EST
    assert s.tick() == "imported" and calls == [DAY]


def test_server_starts_the_schedule_only_when_enabled(tmp_path):
    off = create_app(Settings(api_token=TOKEN, data_dir=tmp_path / "a", worker_enabled=False, summarizer="none",
                              chat="none", _env_file=None))
    assert off.state.mikecast is None
    on = create_app(Settings(api_token=TOKEN, data_dir=tmp_path / "b", worker_enabled=False, summarizer="none",
                             chat="none", mikecast_enabled=True, mikecast_time="06:45", _env_file=None))
    assert on.state.mikecast is not None and on.state.mikecast.at == time(6, 45)
