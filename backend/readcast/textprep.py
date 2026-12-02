"""Turn article text into something that sounds right read aloud, in chunks."""

from __future__ import annotations

import re

_SENTENCE_END = re.compile(r"(?:(?<=[.!?…])|(?<=[.!?…][\"'”’)\]]))\s+(?=[A-Z0-9\"'“‘(\[])")
_URL = re.compile(r"https?://\S+")
_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")


def speech_text(text: str) -> str:
    """Strip things that read badly: URLs, Markdown, bullets, stray symbols."""
    text = _MD_LINK.sub(r"\1", text)
    text = _URL.sub("", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.M)  # headings
    text = re.sub(r"^\s*[-*•]\s+", "", text, flags=re.M)  # bullets
    text = re.sub(r"[*_`~|]+", "", text)
    text = text.replace("&", " and ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def split_paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]


def split_sentences(paragraph: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_END.split(paragraph) if s.strip()]


def chunk_text(text: str, max_chars: int = 2000) -> list[str]:
    """Split at paragraph and sentence boundaries into chunks under max_chars."""
    text = text.strip()
    if not text:
        return []
    chunks: list[str] = []
    current = ""

    def flush() -> None:
        nonlocal current
        if current.strip():
            chunks.append(current.strip())
        current = ""

    for para in split_paragraphs(text):
        for sentence in split_sentences(para):
            while len(sentence) > max_chars:  # a single runaway sentence
                flush()
                cut = sentence.rfind(" ", 0, max_chars)
                cut = cut if cut > max_chars // 2 else max_chars
                chunks.append(sentence[:cut].strip())
                sentence = sentence[cut:].strip()
            if current and len(current) + 1 + len(sentence) > max_chars:
                flush()
            current = f"{current} {sentence}".strip()
        # Paragraph break: end the chunk early once it's mostly full, and keep
        # the pause between paragraphs either way.
        if len(current) > max_chars * 0.75:
            flush()
        elif current:
            current += "\n"
    flush()
    return chunks


def spoken_intro(title: str | None, author: str | None, site: str | None) -> str:
    parts = []
    if title:
        parts.append(title.rstrip(".") + ".")
    byline = []
    if author:
        byline.append(f"By {author}")
    if site:
        byline.append(f"from {site}" if byline else f"From {site}")
    if byline:
        parts.append(" ".join(byline) + ".")
    return " ".join(parts)
