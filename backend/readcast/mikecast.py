"""Daily import of the MikeCast newsletter (mikecast.io) as a Readcast article.

MikeCast publishes each morning's briefing as public JSON at
``<base>/data/YYYY-MM-DD.json`` (usually by about 6:40 AM Eastern). This module
turns that issue's HTML briefing into plain text and saves it as a normal
article, so the worker summarizes it, speaks it, and Discuss works on it like
any other save.

Two ways in:
- ``MikeCastScheduler``: a thread started with the server when
  READCAST_MIKECAST_ENABLED=true. From READCAST_MIKECAST_TIME (07:30) in
  READCAST_MIKECAST_TZ (America/New_York) it imports that day's issue, retrying
  every READCAST_MIKECAST_RETRY_MINUTES until it is out or the window closes.
- The command line, for a manual run or a backfill:
  ``python -m readcast.mikecast [--date YYYY-MM-DD]``. The running server's
  worker picks the new article up within a few seconds.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date as Date
from datetime import datetime, time, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import httpx

from .db import Database
from .pipeline import save_captured
from .urlguard import UnsafeURLError, assert_safe_url, normalize_url

log = logging.getLogger(__name__)

SITE_NAME = "MikeCast"
SOURCE_TYPE = "newsletter"
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_REDIRECTS = 3


class MikeCastError(RuntimeError):
    """The issue couldn't be fetched or read."""


class NotPublished(MikeCastError):
    """There is no issue for that date (yet)."""


# ---------------------------------------------------------------- fetching


def fetch_json(url: str, *, user_agent: str = "Readcast", timeout: float = 20.0,
               max_bytes: int = MAX_JSON_BYTES, allow_private: bool = False,
               transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """GET a JSON document with the same URL checks the crawler uses."""
    headers = {"User-Agent": user_agent, "Accept": "application/json"}
    with httpx.Client(headers=headers, timeout=timeout, follow_redirects=False, transport=transport) as client:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            try:
                assert_safe_url(current, allow_private=allow_private)
            except UnsafeURLError as e:
                raise MikeCastError(str(e)) from e
            try:
                with client.stream("GET", current) as resp:
                    if resp.is_redirect and resp.headers.get("location"):
                        current = urljoin(current, resp.headers["location"])
                        continue
                    # S3 behind CloudFront answers 403 for a key that doesn't exist.
                    if resp.status_code in (403, 404):
                        raise NotPublished(f"No issue at {current} (HTTP {resp.status_code}).")
                    if resp.status_code >= 400:
                        raise MikeCastError(f"mikecast.io answered HTTP {resp.status_code}.")
                    body = bytearray()
                    for chunk in resp.iter_bytes():
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            raise MikeCastError("The issue is too large.")
            except httpx.HTTPError as e:
                raise MikeCastError(f"Couldn't fetch the issue: {e.__class__.__name__}.") from e
            try:
                data = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as e:
                raise MikeCastError("The issue isn't valid JSON.") from e
            if not isinstance(data, dict):
                raise MikeCastError("The issue isn't a JSON object.")
            return data
        raise MikeCastError("Too many redirects.")


# ---------------------------------------------------------------- HTML to text

_BLOCK_TAGS = {"h1", "h2", "h3", "h4", "p", "li"}
_SKIP_TAGS = {"script", "style", "head", "title", "audio", "video", "svg"}
_FOOTER = re.compile(r"^MikeCast Daily Briefing\b", re.IGNORECASE)


class _BriefingParser(HTMLParser):
    """Collects headings, paragraphs and list items as (kind, segments).

    Each segment is (text, inside_link) so a trailing source link can be dropped:
    spoken, "… playoff positions. ESPN" only gets in the way.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[str, list[tuple[str, bool]]]] = []
        self._current: list[tuple[str, bool]] | None = None
        self._kind = ""
        self._skip = 0
        self._link = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self._close()
            self._current, self._kind = [], tag
        elif tag == "a":
            self._link += 1
        elif tag == "br" and self._current is not None:
            self._current.append((" ", False))

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK_TAGS:
            self._close()
        elif tag == "a":
            self._link = max(0, self._link - 1)

    def handle_data(self, data):
        if self._skip or self._current is None:
            return
        self._current.append((data, self._link > 0))

    def close(self):
        super().close()
        self._close()

    def _close(self) -> None:
        if self._current is not None:
            self.blocks.append((self._kind, self._current))
        self._current = None


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def briefing_text(html: str) -> str:
    """The briefing's sections as plain text: headings, paragraphs, bullets."""
    parser = _BriefingParser()
    parser.feed(html)
    parser.close()
    out: list[str] = []
    started = False
    for kind, segments in parser.blocks:
        started = started or kind == "h2"
        if not started:
            continue  # the masthead ("MikeCast", "Daily Briefing, <date>"); the title says it
        if kind == "p":
            while segments and (segments[-1][1] or not segments[-1][0].strip()):
                segments = segments[:-1]  # drop the trailing source link
        text = _squash("".join(s for s, _ in segments))
        if not text or _FOOTER.match(text):
            continue
        if kind == "li":
            # Some issues pack several points into one item as "A. - B. - C."
            out.append("\n".join(f"- {part.strip()}" for part in re.split(r"\s+-\s+", text) if part.strip()))
        elif kind.startswith("h"):
            out.append(f"\n{text}\n")
        else:
            out.append(text)
    return re.sub(r"\n{3,}", "\n\n", "\n\n".join(out)).strip()


# ---------------------------------------------------------------- importing


@dataclass
class ImportResult:
    status: str  # "imported" | "exists"
    article: dict[str, Any]


def issue_url(base_url: str, day: Date) -> str:
    """The article's link: the site's own deep link to that day's briefing."""
    return f"{base_url.rstrip('/')}/?date={day.isoformat()}"


def data_url(base_url: str, day: Date) -> str:
    return f"{base_url.rstrip('/')}/data/{day.isoformat()}.json"


def issue_title(issue: dict[str, Any], day: Date) -> str:
    shown = _squash(str(issue.get("date_display") or "")) or day.strftime("%B %-d, %Y")
    return f"MikeCast Daily Briefing, {shown}"


def import_issue(db: Database, articles_dir: Path, day: Date, *, base_url: str,
                 fetch: Callable[[str], dict[str, Any]], notify: Callable[[], None] | None = None) -> ImportResult:
    """Save one day's issue as a queued article. Saving the same day twice is a no-op."""
    url = issue_url(base_url, day)
    key = normalize_url(url)
    existing = db.get_by_url_key(key)
    if existing is not None:
        return ImportResult("exists", existing)

    issue = fetch(data_url(base_url, day))
    if str(issue.get("date") or day.isoformat()) != day.isoformat():
        raise MikeCastError(f"Asked for {day}, got the issue for {issue.get('date')}.")
    html = issue.get("html_briefing")
    if not isinstance(html, str) or not html.strip():
        raise MikeCastError(f"The {day} issue has no briefing text.")
    title = issue_title(issue, day)
    body = briefing_text(html)
    if len(body.split()) < 20:
        raise MikeCastError(f"The {day} issue's briefing is nearly empty.")

    row = db.create_article(url=url, url_key=key, title=title, source_type=SOURCE_TYPE, status="fetching")
    db.update(row["id"], site_name=SITE_NAME, published_at=day.isoformat())
    save_captured(articles_dir, row["id"], text=f"{title}\n\n{body}")
    row = db.update(row["id"], status="queued") or row
    if notify:
        notify()
    log.info("MikeCast issue for %s saved as article %s", day, row["id"])
    return ImportResult("imported", row)


# ---------------------------------------------------------------- schedule


class MikeCastScheduler:
    """Imports each day's issue once, from `at` local time until `window` later."""

    def __init__(self, importer: Callable[[Date], ImportResult], *, at: time, tz: str,
                 window: timedelta = timedelta(hours=4), retry: timedelta = timedelta(minutes=15),
                 check_seconds: float = 60.0, clock: Callable[[], datetime] | None = None):
        self.importer = importer
        self.at, self.tz = at, ZoneInfo(tz)
        self.window, self.retry = window, retry
        self.check_seconds = check_seconds
        self.clock = clock or (lambda: datetime.now(self.tz))
        self.done: Date | None = None
        self._last_try: datetime | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="readcast-mikecast", daemon=True)
        self._thread.start()
        log.info("MikeCast import scheduled daily at %s %s", self.at.strftime("%H:%M"), self.tz.key)

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)

    def tick(self) -> str | None:
        """One check. Returns what happened, or None when there was nothing to do."""
        now = self.clock().astimezone(self.tz)
        today = now.date()
        start = datetime.combine(today, self.at, tzinfo=self.tz)
        if self.done == today or not (start <= now < start + self.window):
            return None
        if self._last_try is not None and now - self._last_try < self.retry:
            return None
        self._last_try = now
        try:
            result = self.importer(today)
        except NotPublished as e:
            log.info("MikeCast issue for %s isn't out yet; trying again in %s (%s)", today, self.retry, e)
            return "waiting"
        except Exception:
            log.exception("MikeCast import for %s failed; trying again in %s", today, self.retry)
            return "failed"
        self.done = today
        return result.status

    def _run(self) -> None:
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(self.check_seconds)


def build_scheduler(settings, deps, notify: Callable[[], None] | None = None) -> MikeCastScheduler:
    fetch = _fetcher(settings)

    def importer(day: Date) -> ImportResult:
        return import_issue(deps.db, deps.articles_dir, day, base_url=settings.mikecast_base_url,
                            fetch=fetch, notify=notify)

    return MikeCastScheduler(
        importer,
        at=settings.mikecast_time,
        tz=settings.mikecast_tz,
        window=timedelta(hours=settings.mikecast_window_hours),
        retry=timedelta(minutes=settings.mikecast_retry_minutes),
    )


def _fetcher(settings) -> Callable[[str], dict[str, Any]]:
    def fetch(url: str) -> dict[str, Any]:
        return fetch_json(url, user_agent=settings.user_agent, timeout=settings.fetch_timeout_seconds,
                          allow_private=settings.allow_private_urls)

    return fetch


# ---------------------------------------------------------------- command line


def main(argv: list[str] | None = None) -> int:
    from .config import get_settings

    settings = get_settings()
    parser = argparse.ArgumentParser(prog="python -m readcast.mikecast",
                                     description="Save a MikeCast issue as a Readcast article.")
    parser.add_argument("--date", help="YYYY-MM-DD (default: today in READCAST_MIKECAST_TZ)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    day = Date.fromisoformat(args.date) if args.date else datetime.now(ZoneInfo(settings.mikecast_tz)).date()
    settings.articles_dir.mkdir(parents=True, exist_ok=True)
    try:
        result = import_issue(Database(settings.db_path), settings.articles_dir, day,
                              base_url=settings.mikecast_base_url, fetch=_fetcher(settings))
    except MikeCastError as e:
        print(f"MikeCast {day}: {e}")
        return 1
    art = result.article
    if result.status == "exists":
        print(f"MikeCast {day} is already saved: {art['title']} ({art['status']}, id {art['id']})")
    else:
        print(f"Saved {art['title']} (id {art['id']}). The server's worker will summarize and speak it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
