"""Fetch a web page and pull out the readable article.

Fetching follows redirects by hand so every hop passes the URL guard, and
stops reading after a size cap. Extraction uses trafilatura.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx
import trafilatura

from .urlguard import UnsafeURLError, assert_safe_url

MAX_REDIRECTS = 5
MIN_WORDS = 40


class ExtractionError(RuntimeError):
    """The page could not be fetched or held no readable article."""


@dataclass
class FetchedPage:
    url: str  # final URL after redirects
    html: str
    content_type: str


@dataclass
class Article:
    url: str
    title: str | None
    author: str | None
    site_name: str | None
    published_at: str | None
    text: str

    @property
    def word_count(self) -> int:
        return len(self.text.split())


def fetch(
    url: str,
    *,
    user_agent: str,
    timeout: float = 20.0,
    max_bytes: int = 8 * 1024 * 1024,
    allow_private: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> FetchedPage:
    headers = {
        "User-Agent": user_agent,
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
        "Accept-Language": "en-US,en;q=0.8",
    }
    with httpx.Client(headers=headers, timeout=timeout, follow_redirects=False,
                      transport=transport) as client:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            try:
                assert_safe_url(current, allow_private=allow_private)
            except UnsafeURLError as e:
                raise ExtractionError(str(e)) from e
            try:
                with client.stream("GET", current) as resp:
                    if resp.is_redirect:
                        location = resp.headers.get("location")
                        if not location:
                            raise ExtractionError("Redirect without a Location header.")
                        current = urljoin(current, location)
                        continue
                    if resp.status_code >= 400:
                        raise ExtractionError(f"The site answered HTTP {resp.status_code}.")
                    ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                    if ctype == "application/pdf":
                        raise ExtractionError("PDF links aren't supported yet (planned for v2).")
                    if ctype and not (ctype.startswith("text/") or "html" in ctype or "xml" in ctype):
                        raise ExtractionError(f"Not a web page (content type {ctype}).")
                    body = bytearray()
                    for chunk in resp.iter_bytes():
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            raise ExtractionError("The page is too large to save.")
                    encoding = resp.encoding or "utf-8"
                    return FetchedPage(url=str(resp.url), html=body.decode(encoding, errors="replace"),
                                       content_type=ctype)
            except httpx.HTTPError as e:
                raise ExtractionError(f"Couldn't fetch the page: {e.__class__.__name__}.") from e
        raise ExtractionError("Too many redirects.")


def extract(html: str, url: str) -> Article:
    doc = trafilatura.bare_extraction(
        html,
        url=url,
        with_metadata=True,
        include_comments=False,
        include_tables=False,
        favor_precision=True,
    )
    if doc is None:
        raise ExtractionError("No readable article on that page (it may be paywalled or need JavaScript).")
    data = doc if isinstance(doc, dict) else doc.as_dict()
    text = _tidy(data.get("text") or "")
    if len(text.split()) < MIN_WORDS:
        raise ExtractionError("Too little text on that page (it may be paywalled or need JavaScript).")
    return Article(
        url=url,
        title=(data.get("title") or None),
        author=(data.get("author") or None),
        site_name=(data.get("sitename") or data.get("hostname") or None),
        published_at=(data.get("date") or None),
        text=text,
    )


def _tidy(text: str) -> str:
    text = text.replace("\r\n", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
