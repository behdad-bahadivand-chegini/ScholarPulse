"""Small text helpers: HTML stripping, truncation, tokenising."""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

_WS = re.compile(r"\s+")
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")
_WORD = re.compile(r"[a-z0-9][a-z0-9+]*")

STOPWORDS = frozenset(
    """a an and are as at be by for from has have in into is it its of on or that the this to
    was were will with we our their they using use based via new towards toward how what
    which when where who why can about over under between among than then these those such
    also more most other some any each all not no do does did been being i you he she
    research paper study approach method methods""".split()
)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):  # noqa: D401
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in ("p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    if "<" not in text and "&" not in text:
        return normalize_ws(text)
    parser = _TextExtractor()
    try:
        parser.feed(text)
        parser.close()
        out = "".join(parser.parts)
    except Exception:  # malformed markup: fall back to a crude strip
        out = re.sub(r"<[^>]+>", " ", text)
    return normalize_ws(html.unescape(out))


def normalize_ws(text: str) -> str:
    return _WS.sub(" ", text or "").strip()


def truncate(text: str, limit: int, ellipsis: str = "…") -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    cut = text[: max(0, limit - len(ellipsis))]
    space = cut.rfind(" ")
    if space > limit * 0.6:
        cut = cut[:space]
    return cut.rstrip(" ,;:") + ellipsis


def first_sentences(text: str, n: int = 3, max_chars: int = 450) -> str:
    """Extractive summary: the first ``n`` sentences, capped at ``max_chars``."""
    text = normalize_ws(text)
    if not text:
        return ""
    sentences = _SENT.split(text)
    out = " ".join(sentences[:n])
    return truncate(out, max_chars)


def tokens(text: str) -> list[str]:
    return [t for t in _WORD.findall((text or "").lower()) if t not in STOPWORDS and len(t) > 2]
