"""Validate explicit web navigation targets on both hosts."""

import ipaddress
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit, urlunsplit

_URL_SHORTENERS = frozenset({
    "bit.ly", "tinyurl.com", "t.co", "rb.gy", "cutt.ly",
    "shorturl.at", "goo.gl", "ow.ly", "is.gd", "buff.ly",
})
_DANGEROUS_SCHEMES = frozenset({"javascript", "data", "file", "intent", "vbscript"})
_EXECUTABLE_SUFFIXES = (".apk", ".exe", ".msi", ".bat", ".cmd", ".sh", ".scr", ".dmg", ".pkg", ".deb", ".appimage")
_URL_EXTRACT_RE = re.compile(
    r"(?<![\w@./-])(?:(?:[a-z][a-z0-9+.-]*://|(?:javascript|data|file|intent|vbscript):)[^\s<>\"']+"
    r"|(?:(?:[^\W_]+(?:-[^\W_]+)*\.)+(?:xn--[a-z0-9-]+|[^\W\d_]{2,})"
    r"|(?:\d{1,3}\.){3}\d{1,3})(?::\d+)?(?:[/#?][^\s<>\"']*)?(?![\w@-]|\.[\w.-]))",
    re.IGNORECASE,
)


@dataclass
class UrlSafetyReport:
    """Offline heuristic safety assessment for a URL or QR payload."""

    verdict: str  # "safe" | "caution" | "unsafe"
    target: str
    reasons: list[str] = field(default_factory=list)

    def summary(self) -> str:
        if self.verdict == "safe":
            return f"Looks safe: {self.reasons[0] if self.reasons else self.target}"
        prefix = "Unsafe" if self.verdict == "unsafe" else "Caution"
        return f"{prefix}: {'. '.join(self.reasons)}."


def extract_first_url(text: str) -> str | None:
    match = _URL_EXTRACT_RE.search(text or "")
    if not match:
        return None
    url = match.group(0).rstrip(".,;!?")
    while url.endswith(")") and url.count(")") > url.count("("):
        url = url[:-1]
    return url


def assess_url_safety(raw: str) -> UrlSafetyReport:
    """Inspect a URL or QR code payload offline for phishing/spoofing/malware red flags."""
    raw = raw or ""
    text = raw.strip()
    if not text:
        return UrlSafetyReport("caution", "", ["No link or payload was provided"])
    if any(unicodedata.category(c) in ("Cc", "Cf") for c in raw):
        return UrlSafetyReport("unsafe", text, ["Contains hidden control characters"])

    scheme_match = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):", text)
    if scheme_match and "." in scheme_match.group(1) and re.match(r"\d+(?:[/#?]|$)", text[scheme_match.end():]):
        scheme_match = None  # A bare domain with an explicit port.
    if scheme_match:
        scheme = scheme_match.group(1).casefold()
        if scheme in _DANGEROUS_SCHEMES:
            return UrlSafetyReport("unsafe", text, [f"Blocked dangerous '{scheme}:' scheme"])
        if scheme not in ("http", "https"):
            return UrlSafetyReport("caution", text, [f"Triggers external '{scheme}:' action instead of a webpage"])
        if not text[scheme_match.end():].startswith("//"):
            return UrlSafetyReport("unsafe", text, ["Malformed HTTP(S) URL"])

    if "\\" in text or any(char.isspace() for char in text) or len(text) > 2048:
        return UrlSafetyReport("unsafe", text, ["Malformed URL or non-web payload"])
    candidate = text if "://" in text else f"https://{text}"
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return UrlSafetyReport("unsafe", text, ["Malformed URL"])

    host_raw = (parts.hostname or "").strip()
    if not host_raw:
        return UrlSafetyReport("caution", text, ["Does not contain a valid web domain"])

    unsafe_reasons: list[str] = []
    caution_reasons: list[str] = []

    if "@" in parts.netloc:
        unsafe_reasons.append("Contains '@' userinfo spoofing")
    if any(ord(ch) > 127 for ch in host_raw) or "xn--" in host_raw.casefold():
        unsafe_reasons.append("Uses Punycode or non-ASCII lookalike characters")

    try:
        ipaddress.ip_address(host_raw.strip("[]"))
        caution_reasons.append("Points to a raw IP address instead of a named domain")
    except ValueError:
        last_label = host_raw.casefold().rstrip(".").rsplit(".", 1)[-1]
        if re.fullmatch(r"[0-9]+|0x[0-9a-f]*", last_label):
            caution_reasons.append("The browser may interpret this host as a numeric IP address")

    host_lower = host_raw.casefold().rstrip(".")
    if host_lower in _URL_SHORTENERS:
        caution_reasons.append(f"Uses URL shortener ({host_lower}) which hides the real destination")
    if host_lower.count(".") >= 4:
        caution_reasons.append("Unusually deep subdomain chain")
    if parts.scheme == "http":
        caution_reasons.append("Uses unencrypted HTTP instead of HTTPS")
    if host_lower == "localhost" or host_lower.endswith((".localhost", ".local", ".internal")):
        caution_reasons.append("Points to a local hostname")
    filename = unquote(parts.path).rstrip("/").rsplit("/", 1)[-1].split(";", 1)[0]
    if filename.casefold().endswith(_EXECUTABLE_SUFFIXES):
        unsafe_reasons.append("Links directly to an executable or installer file")
    if not unsafe_reasons and not _parse_chrome_url(text):
        caution_reasons.append("Does not contain a valid web domain")

    if unsafe_reasons:
        return UrlSafetyReport("unsafe", text, unsafe_reasons + caution_reasons)
    if caution_reasons:
        return UrlSafetyReport("caution", text, caution_reasons)
    return UrlSafetyReport("safe", text, [f"HTTPS link to {host_lower} with no obvious spoofing or download red flags"])


_CHROME_SHORTCUTS = {
    "chatgpt": "chatgpt.com",
    "chat gpt": "chatgpt.com",
    "chat g p t": "chatgpt.com",
    "github": "github.com",
    "google": "google.com",
    "reddit": "reddit.com",
    "wikipedia": "wikipedia.org",
    "youtube": "youtube.com",
    "you tube": "youtube.com",
    "google meet": "meet.google.com",
    "gmail": "mail.google.com",
    "google mail": "mail.google.com",
    "google calendar": "calendar.google.com",
    "google drive": "drive.google.com",
    "google docs": "docs.google.com",
    "google sheets": "sheets.google.com",
    "linkedin": "linkedin.com",
    "notion": "notion.so",
    "whatsapp": "web.whatsapp.com",
    "discord": "discord.com",
    "amazon": "amazon.com",
    "stackoverflow": "stackoverflow.com",
    "stack overflow": "stackoverflow.com",
}


def known_chrome_host(normalized: str) -> str | None:
    """Resolve a spoken shortcut or known hostname after NLU punctuation stripping."""
    spoken = normalized.replace(" dot ", " ")
    return _CHROME_SHORTCUTS.get(spoken) or next(
        (host for host in _CHROME_SHORTCUTS.values() if host.replace(".", " ") == spoken),
        None,
    )


def chrome_url(target: str) -> str | None:
    target = target.strip()
    target = _CHROME_SHORTCUTS.get(target.casefold(), target)
    if "://" not in target and "/" not in target:
        target = re.sub(r"\s+dot\s+", ".", target, flags=re.IGNORECASE)
    return _parse_chrome_url(target)


def _parse_chrome_url(target: str) -> str | None:
    if not target or len(target) > 2048 or "\\" in target:
        return None
    if any(char.isspace() or unicodedata.category(char) in ("Cc", "Cf") for char in target):
        return None
    try:
        address = target if "://" in target else f"https://{target}"
        parts = urlsplit(address)
        if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
            return None
        host = parts.hostname.encode("idna").decode("ascii")
        port = parts.port
        if ":" in host:
            if not re.fullmatch(r"\[[^\]]+\](?::[0-9]+)?", parts.netloc):
                return None
            host = f"[{ipaddress.IPv6Address(host)}]"
        elif host != "localhost":
            labels = host.rstrip(".").split(".")
            if len(labels) < 2 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels):
                return None
        if parts.netloc.endswith(":") or port == 0:
            return None
    except (ValueError, UnicodeError):
        return None

    authority = host if port is None else f"{host}:{port}"
    return urlunsplit((parts.scheme, authority, parts.path, parts.query, parts.fragment))


def context_web_url(target: str) -> str | None:
    """Validate an observed HTTP(S) target without interpreting voice shortcuts."""
    stripped = target.strip(" ")
    return _parse_chrome_url(stripped)


def peek_url_redirects(target: str) -> str:
    """Opt-in preview for a known shortener, using validated public destinations."""
    from src.core.redirect_peek import inspect_shortener

    url = context_web_url(target)
    if url is None or (urlsplit(url).hostname or "").rstrip(".") not in _URL_SHORTENERS:
        return "Redirect previews are available for recognized HTTP(S) shorteners."
    return inspect_shortener(url)

