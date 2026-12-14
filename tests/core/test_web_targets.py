import socket
import time
from unittest.mock import MagicMock

import pytest

from src.core import redirect_peek
from src.core.conversation_context import ConversationContext
from src.core.web_targets import assess_url_safety, context_web_url, extract_first_url, peek_url_redirects


def test_assess_url_safety_flags_spoofing_shorteners_and_executables():
    assert assess_url_safety("https://github.com/openai").verdict == "safe"
    assert assess_url_safety("http://example.com").verdict == "caution"
    assert assess_url_safety("https://bit.ly/3xyz").verdict == "caution"
    assert assess_url_safety("https://google.com@evil.com/login").verdict == "unsafe"
    assert assess_url_safety("https://xn--pple-43d.com").verdict == "unsafe"
    assert assess_url_safety("https://example.com/dropper.apk").verdict == "unsafe"
    assert assess_url_safety("javascript:alert(1)").verdict == "unsafe"
    assert assess_url_safety("upi://pay?pa=someone@bank").verdict == "caution"


def test_extract_first_url():
    assert extract_first_url("check https://example.com/test?a=1 is safe") == "https://example.com/test?a=1"
    assert extract_first_url("no links here") is None
    assert extract_first_url("See example.com.") == "example.com"
    assert extract_first_url("Contact me@example.com") is None
    assert extract_first_url("Try javascript:alert(1).") == "javascript:alert(1)"


def test_offline_safety_handles_encoded_downloads_and_non_web_qr_payloads():
    assert assess_url_safety("https://example.com/file%2eexe").verdict == "unsafe"
    assert assess_url_safety("https://example.com/\n").verdict == "unsafe"
    assert assess_url_safety("https://127.0.0.1/").verdict == "caution"
    assert context_web_url("google") is None
    assert context_web_url("javascript:alert(1)") is None


def test_redirect_preview_only_activates_for_known_shorteners(monkeypatch):
    inspect = MagicMock(return_value="Reached example.com.")
    monkeypatch.setattr(redirect_peek, "inspect_shortener", inspect)
    assert "recognized HTTP(S) shorteners" in peek_url_redirects("https://example.com")
    inspect.assert_not_called()
    assert peek_url_redirects("bit.ly/item") == "Reached example.com."
    inspect.assert_called_once_with("https://bit.ly/item")


@pytest.mark.parametrize("address", [
    "127.0.0.1", "10.0.0.1", "192.168.0.1", "169.254.1.2", "100.64.0.1", "::1", "fe80::1",
    "::ffff:127.0.0.1", "224.1.1.1",
])
def test_redirect_preview_rejects_nonpublic_dns_results_before_connecting(monkeypatch, address):
    public_dns_row = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))
    other_dns_row = (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_kw: [public_dns_row, other_dns_row])
    connect = MagicMock()
    monkeypatch.setattr(socket, "socket", connect)
    reply = redirect_peek.inspect_shortener("https://bit.ly/item")
    assert "private, local, or reserved address" in reply
    connect.assert_not_called()


def test_peek_checks_every_hop_and_stops_before_an_unsafe_target(monkeypatch):
    request = MagicMock(side_effect=[("https://example.com/first", ""), ("/package.exe", "")])
    monkeypatch.setattr(redirect_peek, "_request_preview", request)
    message = redirect_peek.inspect_shortener("https://bit.ly/item")
    assert "executable or installer" in message
    assert [call.args[0] for call in request.call_args_list] == [
        "https://bit.ly/item", "https://example.com/first",
    ]


def test_peek_follows_at_most_three_redirects_and_can_report_a_title(monkeypatch):
    request = MagicMock(side_effect=[("/one", ""), ("/two", ""), ("/three", ""), (None, "Example page")])
    monkeypatch.setattr(redirect_peek, "_request_preview", request)
    assert 'Page title is "Example page"' in redirect_peek.inspect_shortener("https://bit.ly/item")
    assert request.call_count == 4
    request.reset_mock(side_effect=True)
    request.return_value = ("/next", "")
    with pytest.raises(redirect_peek.PreviewBlocked, match="three-redirect limit"):
        redirect_peek._inspect("https://bit.ly/item", time.monotonic() + 2)
    assert request.call_count == 4


def test_preview_pins_public_address_and_reads_only_a_small_html_prefix(monkeypatch):
    from email.message import Message

    raw_socket = MagicMock()
    raw_socket.__enter__.return_value = raw_socket
    monkeypatch.setattr(socket, "socket", MagicMock(return_value=raw_socket))
    resolve = MagicMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))])
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    tls = MagicMock()
    monkeypatch.setattr(redirect_peek.ssl, "create_default_context", lambda: tls)
    response = MagicMock(status=200)
    response.__enter__.return_value = response
    response.headers = Message()
    response.headers["Content-Type"] = "text/html"
    response.getheader.side_effect = lambda _, default: default
    response.read.return_value = b'<script>"<title>Ignore</title>"</script><title>Example &amp; title</title>'
    connection = MagicMock()
    connection.getresponse.return_value = response
    monkeypatch.setattr(redirect_peek.http.client, "HTTPConnection", lambda *_: connection)

    assert 'Page title is "Example & title"' in redirect_peek.inspect_shortener("https://bit.ly/item")
    raw_socket.connect.assert_called_once_with(("1.1.1.1", 443))
    resolve.assert_called_once()
    tls.wrap_socket.assert_called_once_with(raw_socket, server_hostname="bit.ly")
    response.read.assert_called_once_with(16 * 1024)
    headers = connection.request.call_args.kwargs["headers"]
    assert headers["Host"] == "bit.ly"
    assert "Cookie" not in headers and "Authorization" not in headers


def test_screen_link_memory_expires_independently_of_unrelated_turns():
    now = 0.0
    context = ConversationContext(ttl_sec=90, clock=lambda: now)
    context.remember_screen_link("https://example.com/read")
    now = 1.0
    context.remember_screen_link(None, "https://example.com/qr")
    assert context.recent_screen_link(qr_only=True) == "https://example.com/qr"
    assert context.recent_screen_link() == "https://example.com/qr"
    now = 100.0
    context.record_turn("open firefox", "OPEN_APP", app="firefox")
    assert context.recent_screen_link() is None
