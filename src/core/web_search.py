"""Read-Only, Privacy-Guarded DuckDuckGo Web Q&A Client for Mini Alexa.

Zero LLM, zero cookies, zero JavaScript execution:
- Scrubs queries for secrets, tokens, private paths, and sensitive numbers before any HTTP call.
- Queries DuckDuckGo Instant Answer API + DuckDuckGo Lite HTML snippets under strict size/time caps.
- Ranks returned sentences with CPU TF-IDF and sanitizes all untrusted web text before TTS/IPC.
"""

from __future__ import annotations

import logging
from html.parser import HTMLParser
import re
from typing import Callable, List, Optional, Tuple

import requests
from src.core.tfidf import TfidfIndex, word_terms

logger = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 256 * 1024
REQUEST_TIMEOUT_SEC = 3.5

_SENSITIVE_KEYWORD_RE = re.compile(
    r"\b(?:password|passphrase|passwd|api[\s_-]?key|secret[\s_-]?key|"
    r"private[\s_-]?key|access[\s_-]?token|auth[\s_-]?token|bearer|"
    r"ssh[\s_-]?key|id_rsa|seed\s+phrase|credit\s+card|cvv|ssn)\b",
    re.IGNORECASE,
)
_PRIVATE_PATH_RE = re.compile(
    r"(?:^|\s)(?:/home/|/etc/|/root/|~/|\.ssh/|\.env\b)",
    re.IGNORECASE,
)
_CARD_LIKE_DIGITS_RE = re.compile(r"(?<!\d)(?:\d[\s-]?){13,19}(?!\d)")
_PRIVATE_IP_RE = re.compile(
    r"\b(?:127\.0\.0\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3})\b"
)

_CONTROL_OR_BIDI_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e]")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

_CLIPBOARD_PRIVATE_RE = re.compile(
    r"[@/\\#=]|\b(?:localhost|\d{1,3}(?:\.\d{1,3}){3})\b|"
    r"\b(?:gh[pousr]_\w+|github_pat_\w+|sk-\S+|xox[baprs]-\S+|AKIA[A-Z0-9]{16})\b|"
    r"\b[a-z0-9_-]{24,}\b|(?:\+?\d[\s().-]*){7,}\d",
    re.IGNORECASE,
)
_PUBLIC_URL_ROOT_RE = re.compile(r"https?://([a-z0-9-]+(?:\.[a-z0-9-]+)+)/?", re.IGNORECASE)


def is_sensitive_query(query: str) -> bool:
    """Return True if `query` looks like credentials, private paths, or sensitive PII."""
    q = (query or "").strip()
    if not q:
        return True
    if _SENSITIVE_KEYWORD_RE.search(q):
        return True
    if _PRIVATE_PATH_RE.search(q):
        return True
    if _CARD_LIKE_DIGITS_RE.search(q):
        return True
    if _PRIVATE_IP_RE.search(q):
        return True
    return False


class _TextExtractor(HTMLParser):
    def __init__(self, snippets: bool = False):
        super().__init__(convert_charrefs=True)
        self.snippets = snippets
        self._capture = not snippets
        self._ignored: str | None = None
        self.parts: list[str] = []
        self.results: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self._ignored = tag
        if self.snippets and tag == "td":
            self._capture = "result-snippet" in (dict(attrs).get("class") or "").split()
            self.parts.clear()

    def handle_endtag(self, tag):
        if self._ignored == tag:
            self._ignored = None
        if self.snippets and tag == "td" and self._capture:
            self.results.append(" ".join(self.parts))
            self.parts.clear()
            self._capture = False

    def handle_data(self, data):
        if self._capture and not self._ignored and data.strip():
            self.parts.append(data.strip())


def sanitize_untrusted_text(text: str, max_chars: int = 300) -> str:
    """Strip HTML tags, URLs, control/bidi chars, and clamp length for safe TTS/display."""
    if not text:
        return ""
    # Strip any residual HTML markup
    parser = _TextExtractor()
    parser.feed(text)
    plain = " ".join(parser.parts)
    plain = _URL_RE.sub("", plain)
    plain = _CONTROL_OR_BIDI_RE.sub(" ", plain)
    plain = re.sub(r"\s+", " ", plain).strip()
    if len(plain) > max_chars:
        cut = plain[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:")
        plain = (cut or plain[:max_chars]) + "..."
    return plain


def select_best_sentences(query: str, snippets: List[str], max_sentences: int = 2) -> str:
    """Rank sentences from fetched snippets against `query` using CPU TF-IDF."""
    candidates: List[str] = []
    seen = set()
    for raw_snip in snippets:
        clean = sanitize_untrusted_text(raw_snip, max_chars=800)
        if not clean:
            continue
        for sent in re.split(r"(?<=[.!?])\s+", clean):
            s = sent.strip()
            if len(s) < 18:
                continue
            low = s.lower()
            if low not in seen:
                seen.add(low)
                candidates.append(s)

    if not candidates:
        return ""
    if len(candidates) == 1:
        return sanitize_untrusted_text(candidates[0], max_chars=280)

    index = TfidfIndex([query, *candidates], word_terms)
    scores = index.similarity(query)[1:]
    ranked = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)
    return sanitize_untrusted_text(" ".join(candidates[i] for i in ranked[:max_sentences]), max_chars=280)


class WebSearchClient:
    """Stateless, read-only DuckDuckGo Instant Answer + Lite snippet answerer."""

    IA_URL = "https://api.duckduckgo.com/"
    LITE_URL = "https://lite.duckduckgo.com/lite/"

    def __init__(
        self,
        http_get: Optional[Callable[..., requests.Response]] = None,
        timeout_sec: float = REQUEST_TIMEOUT_SEC,
        max_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        self._http_get = http_get or requests.get
        self.timeout_sec = timeout_sec
        self.max_bytes = max_bytes

    def _safe_get_text(self, url: str, params: dict) -> Optional[str]:
        try:
            resp = self._http_get(
                url,
                params=params,
                headers={"User-Agent": "MiniAlexa/1.0 (+read-only)"},
                cookies={},
                timeout=self.timeout_sec,
                allow_redirects=False,
                stream=True,
            )
            try:
                if resp.status_code != 200:
                    return None
                chunks: List[bytes] = []
                total = 0
                for chunk in resp.iter_content(chunk_size=16384):
                    if not chunk:
                        continue
                    available = self.max_bytes - total
                    chunks.append(chunk[:available])
                    total += len(chunk)
                    if total >= self.max_bytes:
                        break
                return b"".join(chunks).decode("utf-8", errors="replace")
            finally:
                resp.close()
        except Exception as exc:
            logger.debug("Read-only web fetch failed (%s): %s", url, type(exc).__name__)
            return None

    def answer_clipboard_query(self, text: str) -> Tuple[bool, str]:
        """Search short copied text after checking the entire clipboard payload."""
        query = text.strip()
        public_url = _PUBLIC_URL_ROOT_RE.fullmatch(query)
        if public_url:
            query = public_url.group(1)
        if (
            len(query) > 240
            or _CONTROL_OR_BIDI_RE.search(query)
            or _CLIPBOARD_PRIVATE_RE.search(query)
            or re.search(r"(?i)\.(?:local|localhost|internal)(?:\s|$)", query)
            or is_sensitive_query(query)
        ):
            return False, "I blocked the clipboard lookup. Copy a short search phrase without private data."
        ok, answer = self.answer_query(query)
        return (True, answer) if ok else (False, "I couldn't find an answer for the clipboard text.")

    def answer_query(self, query: str) -> Tuple[bool, str]:
        """Search DuckDuckGo safely for `query` and return `(found, spoken_answer)`."""
        clean_q = re.sub(r"\s+", " ", (query or "").strip())
        if len(clean_q) < 2:
            return False, "Please ask a more specific question."

        if is_sensitive_query(clean_q):
            return False, "I blocked that web search because it appears to contain sensitive or private data."

        # 1. DuckDuckGo Instant Answer JSON
        ia_raw = self._safe_get_text(
            self.IA_URL,
            params={"q": clean_q, "format": "json", "no_html": "1", "skip_disambig": "1"},
        )
        if ia_raw:
            try:
                import json

                data = json.loads(ia_raw)
                for key in ("Answer", "AbstractText", "Definition"):
                    val = sanitize_untrusted_text(str(data.get(key) or ""), max_chars=280)
                    if val and len(val) >= 12:
                        return True, val
                related = data.get("RelatedTopics") or []
                for item in related[:3]:
                    if isinstance(item, dict) and item.get("Text"):
                        val = sanitize_untrusted_text(str(item["Text"]), max_chars=260)
                        if val and len(val) >= 15:
                            return True, val
            except Exception as exc:
                logger.debug("DuckDuckGo IA JSON parse failed: %s", exc)

        # 2. DuckDuckGo Lite HTML snippets for niche/random queries
        lite_html = self._safe_get_text(self.LITE_URL, params={"q": clean_q})
        if lite_html:
            parser = _TextExtractor(snippets=True)
            parser.feed(lite_html)
            snippets = parser.results[:5]
            best = select_best_sentences(clean_q, snippets, max_sentences=2)
            if best:
                return True, best

        return False, f"I couldn't find a clear answer for {sanitize_untrusted_text(clean_q, 60)}."
