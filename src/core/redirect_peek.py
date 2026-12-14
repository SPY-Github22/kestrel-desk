"""Bounded, read-only HTTP preview for the explicit short-link safety command."""

from __future__ import annotations

import http.client
import ipaddress
import queue
import socket
import ssl
import threading
import time
import unicodedata
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

from src.core.web_targets import assess_url_safety, context_web_url

_MAX_REDIRECTS = 3
_MAX_BODY_BYTES = 16 * 1024
_TIMEOUT_SECONDS = 5.0
_PREVIEW_SLOT = threading.BoundedSemaphore(1)
_GLOBAL_IPV6 = ipaddress.IPv6Network("2000::/3")
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}


class PreviewBlocked(ValueError):
    pass


def _is_public_ip(raw: str) -> bool:
    address = ipaddress.ip_address(raw)
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        elif address not in _GLOBAL_IPV6 or address.sixtofour or address.teredo:
            return False
    return address.is_global and not address.is_multicast and not address.is_reserved


def _remaining(deadline: float) -> float:
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError
    return seconds


def _page_title(body: bytes) -> str:
    class TitleParser(HTMLParser):
        capture = False
        seen = False

        def __init__(self) -> None:
            super().__init__()
            self.parts: list[str] = []

        def handle_starttag(self, tag: str, attrs: list) -> None:
            if tag == "title" and not self.seen:
                self.capture = self.seen = True

        def handle_endtag(self, tag: str) -> None:
            if tag == "title":
                self.capture = False

        def handle_data(self, data: str) -> None:
            if self.capture:
                self.parts.append(data)

    parser = TitleParser()
    parser.feed(body.decode("utf-8", "replace"))
    value = "".join(parser.parts)
    clean = "".join(" " if unicodedata.category(c) in ("Cc", "Cf") else c for c in value)
    return " ".join(clean.split())[:160]


def _request_preview(url: str, deadline: float) -> tuple[str | None, str]:
    parts = urlsplit(url)
    host = parts.hostname
    default_port = 443 if parts.scheme == "https" else 80
    if host is None or parts.port not in (None, default_port):
        raise PreviewBlocked("Only standard HTTP and HTTPS ports can be previewed")
    if host.rstrip(".").endswith((".local", ".localhost", ".internal")) or host == "localhost":
        raise PreviewBlocked("Local destinations cannot be previewed")

    addresses = socket.getaddrinfo(host, default_port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    if not addresses or any(not _is_public_ip(row[4][0]) for row in addresses):
        raise PreviewBlocked("The name resolves to a private, local, or reserved address")

    # Connect to a checked numeric address while keeping the original TLS name and HTTP Host.
    family, socktype, proto, _, sockaddr = addresses[0]
    with socket.socket(family, socktype, proto) as raw:
        raw.settimeout(_remaining(deadline))
        raw.connect(sockaddr)
        with raw.dup() as cancellation_socket:
            timer = threading.Timer(_remaining(deadline), _interrupt, args=(cancellation_socket,))
            timer.daemon = True
            timer.start()
            connection = http.client.HTTPConnection(host, default_port)
            try:
                connection.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host) if parts.scheme == "https" else raw
                connection.auto_open = False
                path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
                if parts.query:
                    path += "?" + quote(parts.query, safe="/?%:@!$&'()*+,;=-._~")
                connection.request("GET", path, headers={
                    "Host": parts.netloc,
                    "Accept": "text/html, application/xhtml+xml",
                    "Accept-Encoding": "identity",
                    "Range": f"bytes=0-{_MAX_BODY_BYTES - 1}",
                    "Connection": "close",
                })
                with connection.getresponse() as response:
                    if response.status in _REDIRECT_STATUSES:
                        location = response.getheader("Location")
                        if not location:
                            raise PreviewBlocked("The server sent a redirect without a destination")
                        return location, ""
                    disposition = response.getheader("Content-Disposition", "").casefold()
                    if (
                        200 <= response.status < 300
                        and response.headers.get_content_type() in {"text/html", "application/xhtml+xml"}
                        and response.getheader("Content-Encoding", "identity").casefold() == "identity"
                        and not disposition.startswith("attachment")
                    ):
                        return None, _page_title(response.read(_MAX_BODY_BYTES))
                    return None, ""
            finally:
                timer.cancel()
                connection.close()


def _interrupt(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _inspect(url: str, deadline: float) -> str:
    for hops in range(_MAX_REDIRECTS + 1):
        report = assess_url_safety(url)
        if report.verdict == "unsafe":
            raise PreviewBlocked(report.summary())
        web_url = context_web_url(url)
        if not web_url:
            raise PreviewBlocked("The destination is not a valid HTTP(S) URL")
        location, title = _request_preview(web_url, deadline)
        if location is None:
            host = urlsplit(web_url).hostname
            page = f' Page title is "{title}".' if title else ""
            return f"Preview reached {host}. {report.summary()}{page}"
        if hops == _MAX_REDIRECTS:
            raise PreviewBlocked("The link exceeds the three-redirect limit")
        if "\\" in location or any(unicodedata.category(c) in ("Cc", "Cf") for c in location):
            raise PreviewBlocked("The server sent a malformed redirect")
        url = urljoin(web_url, location)
    raise AssertionError("Redirect loop must return or hit its limit")


def inspect_shortener(url: str) -> str:
    """Return after a fixed budget even when the system DNS resolver stalls."""
    if not _PREVIEW_SLOT.acquire(blocking=False):
        return "Another redirect preview is still in progress."
    result: queue.Queue[str] = queue.Queue(maxsize=1)
    deadline = time.monotonic() + _TIMEOUT_SECONDS

    def run() -> None:
        try:
            result.put_nowait(_inspect(url, deadline))
        except PreviewBlocked as exc:
            result.put_nowait(f"Redirect preview stopped. {str(exc).rstrip('.')}.")
        except (OSError, ValueError, http.client.HTTPException):
            result.put_nowait("The redirect preview could not reach the destination.")
        finally:
            _PREVIEW_SLOT.release()

    threading.Thread(target=run, name="MiniAlexaRedirectPeek", daemon=True).start()
    try:
        return result.get(timeout=_remaining(deadline))
    except (queue.Empty, TimeoutError):
        return "The redirect preview timed out."
