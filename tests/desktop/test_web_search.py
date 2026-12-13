"""Unit and adversarial security tests for read-only DuckDuckGo WebSearchClient."""

from unittest.mock import MagicMock

from src.desktop.web_search import (
    WebSearchClient,
    is_sensitive_query,
    sanitize_untrusted_text,
)


def _fake_response(status_code: int, body: bytes):
    resp = MagicMock()
    resp.status_code = status_code
    resp.iter_content.return_value = [body]
    return resp


def test_blocks_sensitive_queries_before_any_http_call():
    mock_get = MagicMock()
    client = WebSearchClient(http_get=mock_get)

    for sensitive in (
        "what is my api_key",
        "search password for wifi",
        "look up /home/sudpy/.ssh/id_rsa",
        "check ~/.env file",
        "search 4532 1234 5678 9012",
        "ping 192.168.1.10",
    ):
        assert is_sensitive_query(sensitive) is True
        ok, msg = client.answer_query(sensitive)
        assert ok is False
        assert "blocked" in msg.lower()

    mock_get.assert_not_called()


def test_sanitizes_html_urls_and_bidi_control_injection():
    dirty = "<script>alert(1)</script><b>Gallium</b> melts at 29.76 °C.\x00\u202E https://evil.example/payload"
    cleaned = sanitize_untrusted_text(dirty)
    assert "<script>" not in cleaned
    assert "http" not in cleaned
    assert "\x00" not in cleaned
    assert "\u202e" not in cleaned.lower()
    assert "Gallium melts at 29.76 °C." in cleaned


def test_instant_answer_and_lite_fallback():
    # 1. Instant Answer path
    ia_json = b'{"AbstractText": "Gallium is a chemical element with symbol Ga and atomic number 31."}'
    client_ia = WebSearchClient(http_get=lambda *a, **kw: _fake_response(200, ia_json))
    ok, ans = client_ia.answer_query("what is gallium")
    assert ok is True
    assert "atomic number 31" in ans

    # 2. Niche query falls back to DuckDuckGo Lite snippets + TF-IDF ranking
    lite_html = (
        b"<html><body><table>"
        b'<tr><td class="result-snippet">Arch Linux uses pacman as its package manager. '
        b"You can clear cached packages with paccache -r safely.</td></tr>"
        b'<tr><td class="result-snippet">Unrelated footer snippet about weather today.</td></tr>'
        b"</table></body></html>"
    )
    calls = {"n": 0}

    def fake_get(url, **_kw):
        calls["n"] += 1
        if "api.duckduckgo.com" in url:
            return _fake_response(200, b"{}")
        return _fake_response(200, lite_html)

    client_lite = WebSearchClient(http_get=fake_get)
    ok_l, ans_l = client_lite.answer_query("how does paccache work in arch linux")
    assert ok_l is True
    assert "paccache" in ans_l.lower()
    assert calls["n"] == 2


def test_clipboard_queries_reject_private_content_before_any_request():
    get = MagicMock()
    client = WebSearchClient(http_get=get)
    for text in (
        "user@example.com", "https://example.com/reset?token=secret",
        "ghp_exampletoken1234567890", "first line\nsecond line",
        "10.0.0.2", "http://example.local/", "see /etc/shadow",
        "ordinary phrase " * 30, "call +1 (555) 123-4567",
    ):
        success, message = client.answer_clipboard_query(text)
        assert not success
        assert text not in message
    get.assert_not_called()


def test_clipboard_queries_use_duckduckgo_with_generic_no_answer():
    get = MagicMock(return_value=_fake_response(200, b"{}"))
    client = WebSearchClient(http_get=get)
    assert client.answer_clipboard_query("cumulus clouds") == (False, "I couldn't find an answer for the clipboard text.")
    assert len(get.call_args_list) == 2
    assert all(call.kwargs["params"]["q"] == "cumulus clouds" for call in get.call_args_list)
    get.reset_mock()
    client.answer_clipboard_query("https://www.example.com/")
    assert get.call_args.kwargs["params"]["q"] == "www.example.com"
