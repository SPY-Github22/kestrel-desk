"""Compatibility imports for the shared read-only search client."""

from src.core.web_search import (
    MAX_RESPONSE_BYTES, REQUEST_TIMEOUT_SEC, WebSearchClient,
    is_sensitive_query, sanitize_untrusted_text, select_best_sentences,
)

__all__ = [
    "MAX_RESPONSE_BYTES", "REQUEST_TIMEOUT_SEC", "WebSearchClient",
    "is_sensitive_query", "sanitize_untrusted_text", "select_best_sentences",
]
