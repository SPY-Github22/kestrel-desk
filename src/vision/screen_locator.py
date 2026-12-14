"""Fast Screen UI Element & Window Locator for Mini Alexa.

Discovers open windows on KDE Plasma Wayland via KWin D-Bus scripting,
interprets natural visual navigation queries (e.g. "where to click to close notepad"),
and resolves exact (x, y) target click coordinates using compositor frame/client
geometry, KDE Breeze titlebar metrics, and optional AT-SPI2 fallback.
"""

from __future__ import annotations

import configparser
import difflib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from src.vision.atspi_locator import AtspiTargetFinder
from src.vision.browser_tabs import BrowserTabStrip, ChromePage, ChromeTabFinder, PageControl, TabControl, is_chrome_window

logger = logging.getLogger(__name__)

OVERLAY_CAPTION_PREFIXES = ("MiniAlexa",)


@dataclass
class WindowInfo:
    """Geometry and metadata for a desktop window reported by KWin."""

    caption: str
    resource_class: str
    resource_name: str
    x: float
    y: float
    width: float
    height: float
    client_x: float
    client_y: float
    client_width: float
    client_height: float
    minimized: bool = False
    active: bool = False
    dock: bool = False
    desktop_window: bool = False
    no_border: bool = False
    stacking_order: int = 0
    pid: int = 0
    internal_id: str = ""
    normal_window: bool = True
    on_current_desktop: bool = True

    @property
    def titlebar_height(self) -> float:
        """Height in pixels of the server-side titlebar (0 if CSD or borderless)."""
        if self.no_border:
            return 0.0
        return max(0.0, self.client_y - self.y)

    @property
    def is_normal_window(self) -> bool:
        """True if this is an inspectable application window (not dock/desktop/Alexa overlay)."""
        if self.dock or self.desktop_window:
            return False
        cap = self.caption or ""
        if any(cap.startswith(prefix) for prefix in OVERLAY_CAPTION_PREFIXES):
            return False
        if self.resource_class in ("plasmashell", "kwin_wayland"):
            return False
        # Filter tiny popups/tooltips (e.g. 43x26 badges) while keeping small app windows
        return self.width >= 60 and self.height >= 45


def window_at_point(x: int, y: int, windows: Sequence[WindowInfo]) -> Optional[WindowInfo]:
    """Find the topmost visible application window at a compositor coordinate."""
    return max(
        (
            w for w in windows
            if w.is_normal_window and w.normal_window and not w.minimized and w.on_current_desktop
            and w.x <= x < w.x + w.width and w.y <= y < w.y + w.height
        ),
        key=lambda w: (w.stacking_order, w.active),
        default=None,
    )


@dataclass
class ScreenQuery:
    """Structured representation of a visual screen lookup request."""

    action: str
    app: Optional[str] = None
    target_hint: Optional[str] = None
    ocr_label: Optional[str] = None
    raw_text: str = ""


@dataclass
class OcrWordBox:
    """Bounding box for a recognized word or merged phrase from Tesseract TSV."""

    text: str
    x: int
    y: int
    width: int
    height: int
    conf: float

    @property
    def cx(self) -> int:
        return self.x + self.width // 2

    @property
    def cy(self) -> int:
        return self.y + self.height // 2


@dataclass
class TargetLocation:
    """Resolved on-screen click coordinates and descriptive feedback."""

    x: int
    y: int
    description: str
    target_app: str
    action: str
    found: bool = True
    window: Optional[WindowInfo] = None
    reason: str = "ok"
    speech: str = ""


# Canonical application aliases mapped to window classes and caption tokens.
APP_SIGNATURES: Dict[str, Dict[str, Any]] = {
    "notepad": {
        "display": "Notepad",
        "aliases": (
            "notepad",
            "note pad",
            "text editor",
            "editor",
            "kwrite",
            "kate",
            "gedit",
            "mousepad",
            "leafpad",
            "featherpad",
            "notes",
            "नोटपैड",
            "टेक्स्ट एडिटर",
        ),
        "classes": {
            "org.kde.kwrite",
            "kwrite",
            "org.kde.kate",
            "kate",
            "gedit",
            "org.gnome.gedit",
            "mousepad",
            "leafpad",
            "featherpad",
            "xed",
            "pluma",
        },
        "caption_hints": ("kwrite", "kate", "notepad", "gedit", "mousepad"),
    },
    "chrome": {
        "display": "Chrome",
        "aliases": ("chrome", "google chrome", "क्रोम"),
        "classes": {"google-chrome", "chromium", "chromium-browser"},
        "caption_hints": ("google chrome", "chromium"),
    },
    "firefox": {
        "display": "Firefox",
        "aliases": ("firefox", "mozilla", "mozilla firefox", "फ़ायरफ़ॉक्स"),
        "classes": {"firefox", "firefox-esr", "librewolf"},
        "caption_hints": ("mozilla firefox", "firefox", "librewolf"),
    },
    "browser": {
        "display": "Browser",
        "aliases": ("browser", "web browser", "ब्राउज़र"),
        "classes": {
            "google-chrome",
            "chromium",
            "chromium-browser",
            "firefox",
            "firefox-esr",
            "brave-browser",
            "vivaldi-stable",
            "microsoft-edge",
            "opera",
        },
        "caption_hints": ("chrome", "firefox", "brave", "vivaldi", "edge"),
    },
    "terminal": {
        "display": "Terminal",
        "aliases": ("terminal", "konsole", "kitty", "console", "shell", "टर्मिनल"),
        "classes": {
            "kitty",
            "org.kde.konsole",
            "konsole",
            "alacritty",
            "org.wezfurlong.wezterm",
            "wezterm",
            "foot",
            "gnome-terminal-server",
        },
        "caption_hints": ("konsole", "kitty", "terminal", "fish", "bash", "zsh"),
    },
    "spotify": {
        "display": "Spotify",
        "aliases": ("spotify", "music player", "स्पॉटीफाई"),
        "classes": {"spotify"},
        "caption_hints": ("spotify",),
    },
    "files": {
        "display": "File Manager",
        "aliases": ("files", "file manager", "dolphin", "folder", "explorer"),
        "classes": {"org.kde.dolphin", "dolphin", "org.gnome.nautilus", "nautilus", "thunar"},
        "caption_hints": ("dolphin", "files", "nautilus", "thunar"),
    },
    "vscode": {
        "display": "VS Code",
        "aliases": ("vscode", "vs code", "visual studio code", "code editor", "code"),
        "classes": {"code", "code-oss", "vscodium", "cursor"},
        "caption_hints": ("visual studio code", "vscodium", "cursor"),
    },
}

_ACTIVE_WINDOW_TOKENS = {
    "this",
    "this window",
    "this app",
    "current",
    "current window",
    "current app",
    "active window",
    "active app",
    "the window",
    "window",
    "screen",
    "it",
    "यह विंडो",
    "इस विंडो",
}

_ACTION_PATTERNS: Tuple[Tuple[str, str], ...] = (
    ("close_tab", r"\b(?:close|shut|exit)\b(?:(?!\bwindows?\b).){0,96}\btabs?\b|\btabs?\s+(?:close|x)\s+button\b"),
    ("new_tab", r"\b(?:new|open(?:\s+a)?\s+new|add)\s+tab\b|नया\s+टैब"),
    ("address_bar", r"\b(?:address|url|search)\s*(?:bar|box|field)\b|\b(?:type|enter)\s+(?:a\s+)?url\b"),
    (
        "close",
        r"\b(?:close|shut|exit|quit|kill)\b|\bx\s+button\b|\bcross\s+button\b"
        r"|(?:बंद\s*(?:करने|करो|कर)|क्लोज़|क्लोज)",
    ),
    ("minimize", r"\b(?:minimi[sz]e|hide)\b|मिनिमाइ[जज़]"),
    ("maximize", r"\b(?:maximi[sz]e|unmaximi[sz]e|restore|full\s*screen)\b|मैक्सिमाइ[जज़]"),
    ("save", r"\b(?:save(?:\s+file|\s+document|\s+changes)?)\b|सेव"),
    ("menu", r"\b(?:menu|hamburger|settings|options|preferences|three\s+dots)\b|मेनू"),
    ("back", r"\b(?:go\s+back|back\s+button|previous\s+page)\b"),
    ("refresh", r"\b(?:refresh|reload)\b"),
    ("open", r"\b(?:open|launch|start)\b|खोल(?:ो|ने)"),
)

_BROWSER_CLASSES = APP_SIGNATURES["browser"]["classes"]


def read_breeze_button_layout(kwinrc_path: Optional[str] = None) -> Tuple[str, str]:
    """Read (ButtonsOnLeft, ButtonsOnRight) from KDE kwinrc (defaults 'M', 'IAX')."""
    path = kwinrc_path or os.path.expanduser("~/.config/kwinrc")
    left, right = "M", "IAX"
    if not os.path.exists(path):
        return left, right
    try:
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(path, encoding="utf-8")
        section = "org.kde.kdecoration2"
        if parser.has_section(section):
            if parser.has_option(section, "ButtonsOnLeft"):
                left = parser.get(section, "ButtonsOnLeft").strip()
            if parser.has_option(section, "ButtonsOnRight"):
                val = parser.get(section, "ButtonsOnRight").strip()
                if val:
                    right = val
    except Exception as exc:
        logger.debug("Could not read kwinrc button layout: %s", exc)
    return left, right


def parse_screen_query(query: str) -> ScreenQuery:
    """Interpret natural English/Hindi screen guidance text into (action, app)."""
    cleaned = re.sub(r"[?!.,'\"]+", " ", (query or "").strip().lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    action = "window"
    for act_name, pattern in _ACTION_PATTERNS:
        if re.search(pattern, cleaned):
            action = act_name
            break

    matched_app: Optional[str] = None
    # Match longest alias first so "google chrome" wins over "chrome"
    alias_pairs: List[Tuple[str, str]] = []
    for canonical, meta in APP_SIGNATURES.items():
        for alias in meta["aliases"]:
            alias_pairs.append((alias, canonical))
    alias_pairs.sort(key=lambda item: len(item[0]), reverse=True)

    for alias, canonical in alias_pairs:
        if re.search(rf"(?:^|\s){re.escape(alias)}(?:$|\s)", cleaned):
            matched_app = canonical
            break

    # If no curated app matched, check for "close <app>" / "in <app>" / "for <app>" / "of <app>"
    target_hint: Optional[str] = None
    if matched_app is None:
        generic_patterns = (
            r"(?:in|on|for|of)\s+(?:the\s+|my\s+)?([a-z0-9\u0900-\u097F_-]+(?:\s+[a-z0-9_-]+)?)$",
            r"\b(?:close|minimize|minimise|maximize|maximise|save|find|show)\s+(?:the\s+|my\s+)?([a-z0-9\u0900-\u097F_-]+)$",
        )
        ignore_tokens = {
            "button",
            "window",
            "this",
            "it",
            "screen",
            "tab",
            "menu",
            "file",
            "bar",
            "click",
            "there",
            "here",
            "me",
        }
        for pat in generic_patterns:
            m = re.search(pat, cleaned)
            if m:
                candidate = m.group(1).strip()
                if candidate and candidate not in _ACTIVE_WINDOW_TOKENS and candidate not in ignore_tokens:
                    last_word = candidate.split()[-1]
                    if last_word not in ignore_tokens:
                        target_hint = candidate
                        break

    ocr_label = _extract_ocr_label(cleaned, action=action, matched_app=matched_app)
    return ScreenQuery(
        action=action,
        app=matched_app,
        target_hint=target_hint,
        ocr_label=ocr_label,
        raw_text=query,
    )


_KNOWN_APP_SURFACE_TOKENS = {
    alias
    for meta in APP_SIGNATURES.values()
    for alias in meta["aliases"]
} | set(_ACTIVE_WINDOW_TOKENS)

_RISKY_ACTIONS = {"close", "close_tab", "lock", "shutdown", "reboot", "sleep", "logout"}
_RISKY_KEYWORDS_RE = re.compile(
    r"\b(?:close|quit|exit|kill|delete|remove|erase|clear|discard|trash|"
    r"format|uninstall|terminate|shut\s*down|reboot|restart|sleep|suspend|"
    r"logout|log\s*out|sign\s*out|send|submit|pay|purchase|checkout|buy|transfer)\b",
    re.IGNORECASE,
)


def is_risky_target(action: str, label: str = "", raw_query: str = "") -> bool:
    """Return True if interacting with the target is potentially destructive or irreversible."""
    if action in _RISKY_ACTIONS:
        return True
    combined = f"{label} {raw_query}".strip()
    return bool(_RISKY_KEYWORDS_RE.search(combined))


def _extract_ocr_label(cleaned: str, action: str, matched_app: Optional[str]) -> Optional[str]:
    """Extract an in-app visible text label (e.g. 'ChatGPT', 'Sign In') when requested."""
    if action in ("close", "minimize", "maximize", "open", "address_bar", "back", "refresh"):
        return None

    # Remove trailing app clause like "in firefox", "on chrome", "for notepad"
    work = re.sub(
        r"\s+(?:in|on|inside|from|for|of)\s+(?:the\s+|my\s+)?[a-z0-9\s_-]+$",
        "",
        cleaned,
    ).strip()

    patterns = (
        r"^(?:show\s+me\s+|tell\s+me\s+)?where\s+(?:is|are|can\s+i\s+(?:find|click)|to\s+(?:click|find))\s+(?:the\s+)?(.+)$",
        r"^(?:find|locate|point(?:\s+(?:to|at|out))?|highlight|click(?:\s+on)?|press|tap|hit|select)\s+(?:the\s+)?(.+)$",
    )
    candidate: Optional[str] = None
    for pat in patterns:
        m = re.match(pat, work)
        if m:
            candidate = m.group(1).strip()
            break

    if not candidate:
        return None

    # Trim generic UI suffix words ("chatgpt tab" -> "chatgpt", "sign in button" -> "sign in")
    candidate = re.sub(
        r"\s+(?:button|tab|icon|link|menu|option|item|field|box|bar)$",
        "",
        candidate,
    ).strip()
    candidate = re.sub(r"^(?:the|a|an)\s+", "", candidate).strip()

    if not candidate or len(candidate) < 2:
        return None
    if candidate in _KNOWN_APP_SURFACE_TOKENS:
        return None
    if matched_app and candidate == matched_app:
        return None

    return candidate


def parse_tesseract_tsv(
    tsv_text: str,
    offset_x: int = 0,
    offset_y: int = 0,
    scale: float = 1.0,
    min_conf: float = 25.0,
) -> List[OcrWordBox]:
    """Parse Tesseract `--psm 11 tsv` output into global-coordinate `OcrWordBox` items."""
    boxes: List[OcrWordBox] = []
    if not tsv_text or scale <= 0:
        return boxes

    lines = tsv_text.splitlines()
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) < 12:
            continue
        raw_word = parts[11].strip()
        if not raw_word:
            continue
        try:
            conf = float(parts[10])
            left = float(parts[6])
            top = float(parts[7])
            width = float(parts[8])
            height = float(parts[9])
        except ValueError:
            continue
        if conf < min_conf or width <= 1 or height <= 1:
            continue

        boxes.append(
            OcrWordBox(
                text=raw_word,
                x=round(offset_x + left / scale),
                y=round(offset_y + top / scale),
                width=max(2, round(width / scale)),
                height=max(2, round(height / scale)),
                conf=conf,
            )
        )
    return boxes


def match_ocr_target(query_phrase: str, boxes: Sequence[OcrWordBox]) -> Optional[OcrWordBox]:
    """Find best matching single-word or adjacent multi-word bounding box for `query_phrase`."""
    q_clean = re.sub(r"[^\w\s]+", " ", (query_phrase or "").lower()).strip()
    q_tokens = q_clean.split()
    if not q_tokens or not boxes:
        return None

    best_score = 0.0
    best_box: Optional[OcrWordBox] = None
    n = len(q_tokens)

    # Sort reading-order top-to-bottom, left-to-right so adjacent phrase spans align
    ordered = sorted(boxes, key=lambda b: (b.y // 16, b.x))

    if n > 1:
        for i in range(len(ordered) - n + 1):
            window_slice = ordered[i : i + n]
            # Verify words share roughly the same horizontal text band and sit nearby horizontally
            y_spread = max(b.cy for b in window_slice) - min(b.cy for b in window_slice)
            max_h = max(b.height for b in window_slice)
            if y_spread > max(16, max_h * 0.9):
                continue

            horizontal_ok = True
            for a, b in zip(window_slice, window_slice[1:]):
                gap = b.x - (a.x + a.width)
                if gap < -10 or gap > 140:
                    horizontal_ok = False
                    break
            if not horizontal_ok:
                continue

            joined = " ".join(re.sub(r"[^\w]+", "", w.text.lower()) for w in window_slice).strip()
            ratio = 1.0 if joined == q_clean else difflib.SequenceMatcher(None, q_clean, joined).ratio()
            if ratio >= 0.78:
                avg_conf = sum(w.conf for w in window_slice) / n
                score = ratio * 100.0 + min(20.0, avg_conf * 0.15)
                if score > best_score:
                    x1 = min(w.x for w in window_slice)
                    y1 = min(w.y for w in window_slice)
                    x2 = max(w.x + w.width for w in window_slice)
                    y2 = max(w.y + w.height for w in window_slice)
                    best_score = score
                    best_box = OcrWordBox(
                        text=" ".join(w.text for w in window_slice),
                        x=x1,
                        y=y1,
                        width=max(2, x2 - x1),
                        height=max(2, y2 - y1),
                        conf=avg_conf,
                    )

    # Single-word / combined-token comparison (handles "ChatGPT", "Extensions", etc.)
    compact_q = "".join(q_tokens)
    for b in ordered:
        b_norm = re.sub(r"[^\w]+", "", b.text.lower())
        if not b_norm:
            continue
        if b_norm == compact_q:
            ratio = 1.0
        elif len(compact_q) >= 4 and compact_q in b_norm:
            ratio = 0.88
        else:
            ratio = difflib.SequenceMatcher(None, compact_q, b_norm).ratio()

        if ratio >= 0.78:
            score = ratio * 100.0 + min(20.0, b.conf * 0.15)
            if score > best_score:
                best_score = score
                best_box = b

    return best_box


class OcrTargetFinder:
    """CPU-only Tier 2 screen text locator using KDE Spectacle + Tesseract TSV."""

    def __init__(
        self,
        screen_capturer: Optional[Callable[[str], bool]] = None,
        ocr_runner: Optional[Callable[[str], str]] = None,
    ) -> None:
        self._capture = screen_capturer or self._default_capture_screen
        self._run_ocr = ocr_runner or self._default_tesseract_tsv

    @staticmethod
    def _default_capture_screen(out_path: str, timeout: float = 3.0) -> bool:
        if not shutil.which("spectacle"):
            return False
        try:
            proc = subprocess.run(
                ["spectacle", "-f", "-b", "-n", "-o", out_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
            return proc.returncode == 0 and os.path.exists(out_path)
        except Exception as exc:
            logger.debug("Spectacle capture failed: %s", exc)
            return False

    @staticmethod
    def _default_tesseract_tsv(image_path: str, timeout: float = 3.0) -> str:
        if not shutil.which("tesseract"):
            return ""
        try:
            proc = subprocess.run(
                ["tesseract", image_path, "stdout", "--psm", "11", "tsv"],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            return proc.stdout if proc.returncode == 0 else ""
        except Exception as exc:
            logger.debug("Tesseract OCR failed: %s", exc)
            return ""

    def find_text(
        self,
        label_query: str,
        window: Optional[WindowInfo] = None,
        query_hint: str = "",
    ) -> Optional[OcrWordBox]:
        """Locate visible UI text matching `label_query` on screen or inside `window`."""
        if not label_query:
            return None
        return match_ocr_target(label_query, self.read_words(window, query_hint=query_hint))

    def read_words(
        self, window: Optional[WindowInfo], *, query_hint: str = "", deadline: Optional[float] = None,
        desktop_size: Optional[Tuple[int, int]] = None,
    ) -> List[OcrWordBox]:
        def remaining() -> float:
            return 3.0 if deadline is None else min(3.0, deadline - time.monotonic())

        fd_shot, shot_path = tempfile.mkstemp(prefix="minialexa_ocr_raw_", suffix=".png")
        os.close(fd_shot)
        fd_proc, proc_path = tempfile.mkstemp(prefix="minialexa_ocr_proc_", suffix=".png")
        os.close(fd_proc)

        try:
            timeout = remaining()
            if timeout <= 0:
                return []
            captured = (
                self._default_capture_screen(shot_path, timeout) if self._capture == self._default_capture_screen
                else self._capture(shot_path)
            )
            if not captured:
                return []

            from PIL import Image, ImageOps
            import numpy as np

            img = Image.open(shot_path).convert("L")
            img_w, img_h = img.size
            if desktop_size and img.size != desktop_size:
                img = img.resize(desktop_size, Image.Resampling.LANCZOS)
                img_w, img_h = img.size

            use_crop = False
            if window is not None and window.width > 40 and window.height > 40:
                raw_x1 = int(window.x)
                raw_y1 = int(window.y)
                raw_x2 = int(window.x + window.width)
                max_h = 220 if re.search(r"\b(?:tab|toolbar|bookmark|address|menu|header)\b", query_hint.lower()) else int(window.height)
                raw_y2 = raw_y1 + max(60, max_h)

                crop_x = max(0, raw_x1)
                crop_y = max(0, raw_y1)
                crop_x2 = min(img_w, raw_x2)
                crop_y2 = min(img_h, raw_y2)
                if crop_x2 - crop_x >= 40 and crop_y2 - crop_y >= 40:
                    crop = img.crop((crop_x, crop_y, crop_x2, crop_y2))
                    use_crop = True

            if not use_crop:
                crop_x, crop_y = 0, 0
                crop = img

            arr = np.asarray(crop)
            # Auto-invert dark-theme UI surfaces so white-on-dark labels match Tesseract dark-on-light training
            if float(arr.mean()) < 128.0:
                enhanced = ImageOps.autocontrast(ImageOps.invert(crop))
            else:
                enhanced = ImageOps.autocontrast(crop)

            scale = 2.0
            upscaled = enhanced.resize(
                (max(4, int(enhanced.width * scale)), max(4, int(enhanced.height * scale))),
                Image.Resampling.LANCZOS,
            )
            upscaled.save(proc_path)

            timeout = remaining()
            if timeout <= 0:
                return []
            tsv = (
                self._default_tesseract_tsv(proc_path, timeout) if self._run_ocr == self._default_tesseract_tsv
                else self._run_ocr(proc_path)
            )
            return parse_tesseract_tsv(tsv, offset_x=crop_x, offset_y=crop_y, scale=scale)
        except Exception as exc:
            logger.debug("OCR target finder failed: %s", exc)
            return []
        finally:
            for p in (shot_path, proc_path):
                try:
                    if os.path.exists(p):
                        os.unlink(p)
                except OSError:
                    pass


class KWinWindowProvider:
    """Fast KDE Plasma Wayland window enumerator via QtDBus KWin Scripting."""

    DBUS_PATH = "/ScreenLocator"

    def __init__(self, bus_timeout_sec: float = 1.0) -> None:
        self.bus_timeout_sec = bus_timeout_sec
        self.dbus_service = f"org.minialexa.ScreenLocator.p{os.getpid()}"
        self._dbus_lock = threading.Lock()
        self._bridge: Optional[Any] = None
        if threading.current_thread() is threading.main_thread():
            self._ensure_qt_bridge()

    def _ensure_qt_bridge(self) -> Optional[Any]:
        """Lazily create QtDBus signal receiver bound to Qt's main event thread."""
        if self._bridge is not None:
            return self._bridge

        try:
            from PyQt6.QtCore import QCoreApplication, QObject, Qt, pyqtSignal, pyqtSlot
            from PyQt6.QtDBus import QDBusConnection, QDBusInterface
        except Exception as exc:
            logger.debug("PyQt6.QtDBus unavailable: %s", exc)
            return None

        app = QCoreApplication.instance()
        if app is None:
            return None

        service_name = self.dbus_service
        timeout_ms = max(1, int(self.bus_timeout_sec * 1000))

        class _KWinScriptBridge(QObject):
            _trigger_query = pyqtSignal(str, str)

            def __init__(self) -> None:
                super().__init__()
                self.event = threading.Event()
                self.payload: Optional[str] = None
                self.request_id = ""
                self.bus = QDBusConnection.sessionBus()
                self.bus.registerService(service_name)
                self.bus.registerObject(
                    KWinWindowProvider.DBUS_PATH,
                    self,
                    QDBusConnection.RegisterOption.ExportAllSlots,
                )
                self._trigger_query.connect(self._run_script_on_qt_thread, Qt.ConnectionType.QueuedConnection)

            @pyqtSlot(str, str)
            def report(self, request_id: str, json_payload: str) -> None:
                if request_id == self.request_id:
                    self.payload = json_payload
                    self.event.set()

            @pyqtSlot(str, str)
            def _run_script_on_qt_thread(self, request_id: str, script_source: str) -> None:
                if request_id == self.request_id:
                    self._exec_kwin_js(request_id, script_source)

            def _exec_kwin_js(self, request_id: str, script_source: str) -> None:
                fd, path = tempfile.mkstemp(prefix="minialexa_kwin_", suffix=".js")
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as fh:
                        fh.write(script_source)
                    scripting = QDBusInterface(
                        "org.kde.KWin",
                        "/Scripting",
                        "org.kde.kwin.Scripting",
                        self.bus,
                    )
                    scripting.setTimeout(timeout_ms)
                    if not scripting.isValid():
                        self.report(request_id, "")
                        return
                    reply = scripting.call("loadScript", path, "minialexa_locator")
                    args = reply.arguments()
                    if not args:
                        self.report(request_id, "")
                        return
                    sid = args[0]
                    script_obj = QDBusInterface(
                        "org.kde.KWin",
                        f"/Scripting/Script{sid}",
                        "org.kde.kwin.Script",
                        self.bus,
                    )
                    script_obj.setTimeout(timeout_ms)
                    script_obj.call("run")
                    script_obj.call("stop")
                except Exception as exc:
                    logger.debug("KWin scripting DBus error: %s", exc)
                    self.report(request_id, "")
                finally:
                    try:
                        os.unlink(path)
                    except OSError:
                        pass

        bridge = _KWinScriptBridge()
        # Move bridge to Qt main thread if constructed from a worker thread
        if threading.current_thread() is not threading.main_thread() and app.thread():
            bridge.moveToThread(app.thread())
        self._bridge = bridge
        return bridge

    _WINDOW_JSON_JS = """
function describeWindow(w) {
    if (!w) return null;
    var desktops = w.desktops || [];
    var onCurrentDesktop = desktops.length === 0 || Boolean(w.onAllDesktops);
    for (var i = 0; i < desktops.length; i++) {
        if (desktops[i] === workspace.currentDesktop) onCurrentDesktop = true;
    }
    var activities = w.activities || [];
    var onCurrentActivity = activities.length === 0 || !workspace.currentActivity;
    for (var j = 0; j < activities.length; j++) {
        if (activities[j] === workspace.currentActivity) onCurrentActivity = true;
    }
    return {
        caption: String(w.caption || ""),
        resourceClass: String(w.resourceClass || ""),
        resourceName: String(w.resourceName || ""),
        x: w.frameGeometry.x,
        y: w.frameGeometry.y,
        width: w.frameGeometry.width,
        height: w.frameGeometry.height,
        client_x: w.clientGeometry.x,
        client_y: w.clientGeometry.y,
        client_width: w.clientGeometry.width,
        client_height: w.clientGeometry.height,
        minimized: Boolean(w.minimized),
        active: Boolean(w.active),
        dock: Boolean(w.dock),
        desktopWindow: Boolean(w.desktopWindow),
        noBorder: Boolean(w.noBorder),
        stackingOrder: Number(w.stackingOrder || 0),
        pid: Number(w.pid || 0),
        internalId: String(w.internalId || ""),
        normalWindow: w.normalWindow !== false,
        onCurrentDesktop: onCurrentDesktop && onCurrentActivity
    };
}
"""

    @staticmethod
    def _window_from_json(item: dict) -> WindowInfo:
        return WindowInfo(
            caption=item.get("caption", ""),
            resource_class=item.get("resourceClass", ""),
            resource_name=item.get("resourceName", ""),
            x=float(item.get("x", 0.0)),
            y=float(item.get("y", 0.0)),
            width=float(item.get("width", 0.0)),
            height=float(item.get("height", 0.0)),
            client_x=float(item.get("client_x", item.get("x", 0.0))),
            client_y=float(item.get("client_y", item.get("y", 0.0))),
            client_width=float(item.get("client_width", item.get("width", 0.0))),
            client_height=float(item.get("client_height", item.get("height", 0.0))),
            minimized=bool(item.get("minimized", False)),
            active=bool(item.get("active", False)),
            dock=bool(item.get("dock", False)),
            desktop_window=bool(item.get("desktopWindow", False)),
            no_border=bool(item.get("noBorder", False)),
            stacking_order=int(item.get("stackingOrder", 0)),
            pid=int(item.get("pid", 0)),
            internal_id=str(item.get("internalId", "")),
            normal_window=bool(item.get("normalWindow", True)),
            on_current_desktop=bool(item.get("onCurrentDesktop", True)),
        )

    def _query_json(self, script: str, expression: str, default: Any) -> Any:
        report = (
            f'callDBus("{self.dbus_service}", "{self.DBUS_PATH}", "", '
            f'"report", JSON.stringify({expression}));'
        )
        raw = self._run_kwin_query(f"{script}\n{report}")
        try:
            return json.loads(raw) if raw else default
        except json.JSONDecodeError as exc:
            logger.debug("Failed to parse KWin JSON: %s", exc)
            return default

    def list_windows(self) -> List[WindowInfo]:
        """Return all open windows from KWin with exact compositor geometries."""
        script = self._WINDOW_JSON_JS + """
var wins = workspace.windowList();
var out = [];
for (var i = 0; i < wins.length; i++) out.push(describeWindow(wins[i]));
"""
        return [self._window_from_json(item) for item in self._query_json(script, "out", [])]

    @staticmethod
    def _cursor_from_json(point: Any) -> Optional[Tuple[int, int]]:
        if isinstance(point, list) and len(point) == 2 and all(
            type(value) in (int, float) and math.isfinite(value) for value in point
        ):
            return int(point[0]), int(point[1])
        return None

    def get_cursor_pos(self) -> Optional[Tuple[int, int]]:
        """Return the current global Wayland cursor coordinates."""
        point = self._query_json("", "[workspace.cursorPos.x, workspace.cursorPos.y]", None)
        return self._cursor_from_json(point)

    def get_desktop_size(self) -> Optional[Tuple[int, int]]:
        """Return the logical size of the whole output layout."""
        size = self._query_json("var size = workspace.virtualScreenSize;", "[size.width, size.height]", None)
        dimensions = self._cursor_from_json(size)
        return dimensions if dimensions and min(dimensions) > 0 else None

    def get_screen_context(self) -> Tuple[Optional[WindowInfo], Optional[Tuple[int, int]], List[WindowInfo]]:
        """Sample cursor, active window and windows at the cursor in one KWin query."""
        script = self._WINDOW_JSON_JS + """
var p = workspace.cursorPos;
var wins = workspace.stackingOrder || workspace.windowList();
var under = [];
for (var i = 0; i < wins.length; i++) {
    var w = wins[i];
    if (w.minimized || w.dock || w.desktopWindow || w.normalWindow === false) continue;
    var g = w.frameGeometry;
    if (g.x <= p.x && p.x < g.x + g.width && g.y <= p.y && p.y < g.y + g.height) {
        under.push(describeWindow(w));
    }
}
"""
        data = self._query_json(script, "[describeWindow(workspace.activeWindow), [p.x, p.y], under]", None)
        if not data:
            return None, None, []
        active, point, windows = data
        return (
            self._window_from_json(active) if active else None,
            self._cursor_from_json(point),
            [self._window_from_json(item) for item in windows],
        )

    def raise_window(self, window: WindowInfo) -> bool:
        """Unminimize and activate target window in KWin so its controls are visible."""
        if not window.internal_id and not window.pid:
            return False

        target_id_json = json.dumps(window.internal_id)
        target_cap_json = json.dumps(window.caption)
        js_code = f"""
var wins = workspace.windowList();
var found = false;
for (var i = 0; i < wins.length; i++) {{
    var w = wins[i];
    if (({target_id_json} !== "" && String(w.internalId) === {target_id_json})
        || (w.pid === {int(window.pid)} && String(w.caption) === {target_cap_json})) {{
        if (w.minimized) w.minimized = false;
        workspace.activeWindow = w;
        found = true;
        break;
    }}
}}
callDBus("{self.dbus_service}", "{self.DBUS_PATH}", "", "report", JSON.stringify({{ok: found}}));
"""
        raw = self._run_kwin_query(js_code)
        return bool(raw and '"ok":true' in raw.replace(" ", ""))

    def _run_kwin_query(self, script_source: str) -> Optional[str]:
        """Execute KWin JS snippet cleanly across Qt or worker threads."""
        with self._dbus_lock:
            bridge = self._ensure_qt_bridge()
            if bridge is None:
                return None

            bridge.payload = None
            bridge.event.clear()
            request_id = str(time.monotonic_ns())
            bridge.request_id = request_id
            script_source = script_source.replace('"report",', f'"report", "{request_id}",', 1)

            from PyQt6.QtCore import QCoreApplication, QEventLoop, QTimer

            app = QCoreApplication.instance()
            is_main = threading.current_thread() is threading.main_thread()

            if is_main and app is not None:
                bridge._exec_kwin_js(request_id, script_source)
                if not bridge.event.is_set():
                    loop = QEventLoop()
                    deadline = time.monotonic() + self.bus_timeout_sec
                    timer = QTimer()

                    def _check() -> None:
                        if bridge.event.is_set() or time.monotonic() >= deadline:
                            loop.quit()

                    timer.timeout.connect(_check)
                    timer.start(5)
                    loop.exec()
                    timer.stop()
            else:
                bridge._trigger_query.emit(request_id, script_source)
                bridge.event.wait(timeout=self.bus_timeout_sec)

            bridge.request_id = ""
            return bridge.payload


class ScreenLocator:
    """Resolves visual screen navigation queries into exact target click points."""

    def __init__(
        self,
        window_lister: Optional[Callable[[], List[WindowInfo]]] = None,
        window_raiser: Optional[Callable[[WindowInfo], bool]] = None,
        kwin_provider: Optional[KWinWindowProvider] = None,
        buttons_on_right: Optional[str] = None,
        buttons_on_left: Optional[str] = None,
        ocr_finder: Optional[OcrTargetFinder] = None,
        atspi_finder: Optional[AtspiTargetFinder] = None,
        chrome_tab_finder: Optional[ChromeTabFinder] = None,
    ) -> None:
        self._provider = kwin_provider or KWinWindowProvider()
        self._window_lister = window_lister or self._provider.list_windows
        self._window_raiser = window_raiser or self._provider.raise_window
        self._buttons_on_right = buttons_on_right
        self._buttons_on_left = buttons_on_left
        self._ocr_finder = ocr_finder or OcrTargetFinder()
        if atspi_finder is not None:
            self._atspi_finder = atspi_finder
        elif ocr_finder is not None:
            # Isolated OCR test mode: keep AT-SPI inert unless explicitly injected
            self._atspi_finder = AtspiTargetFinder(auto_enable_bus=False, node_collector=lambda _a: [])
        else:
            self._atspi_finder = AtspiTargetFinder()
        self._chrome_tab_finder = chrome_tab_finder or ChromeTabFinder(self._atspi_finder)

    def chrome_window(self, *, raise_if_unique: bool = False, resume_from_terminal: str = "") -> Optional[WindowInfo]:
        """Select the actual focused Chrome window, or focus one unambiguous candidate."""
        normal = [window for window in self._window_lister() if window.is_normal_window and window.internal_id]
        windows = [window for window in normal if is_chrome_window(window)]
        active = next((window for window in windows if window.active and not window.minimized), None)
        if active:
            return active
        if resume_from_terminal:
            terminal_classes = APP_SIGNATURES["terminal"]["classes"]
            if not any(
                window.active and {window.resource_class.casefold(), window.resource_name.casefold()} & terminal_classes
                for window in normal
            ):
                return None
            candidates = [window for window in windows if window.internal_id == resume_from_terminal]
        else:
            candidates = windows if raise_if_unique else []
        if len(candidates) != 1:
            return None
        candidate = candidates[0]
        if not self._window_raiser(candidate):
            return None
        for _ in range(3):
            time.sleep(0.08)
            active = self.chrome_window()
            if active and active.internal_id == candidate.internal_id:
                return active
        return None

    def read_chrome_tabs(self, window: WindowInfo) -> Optional[BrowserTabStrip]:
        """Read the native Chrome strip for a compositor-verified window."""
        return self._chrome_tab_finder.read(window)

    def active_chrome_page(self, deadline: Optional[float] = None) -> Optional[Tuple[WindowInfo, ChromePage]]:
        window = self.chrome_window()
        if window is None:
            return None
        budget = time.monotonic() + 0.75
        page = self._chrome_tab_finder.read_page(window, deadline=min(budget, deadline) if deadline else budget)
        return (window, page) if page else None

    def wait_for_ui_target(
        self, labels: Sequence[str], timeout_sec: float = 6.0, *,
        accept_page: Callable[[WindowInfo, ChromePage], bool],
        roles: Sequence[str], allow_ocr: bool = True,
    ) -> Optional[Tuple[WindowInfo, ChromePage, PageControl]]:
        """Wait for an exact visible label on a caller-verified Chrome page."""
        labels = tuple(label.casefold() for label in labels)
        deadline = time.monotonic() + timeout_sec
        next_ocr = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            current = self.active_chrome_page(deadline)
            if current is not None:
                window, page = current
                if accept_page(window, page):
                    matches = [
                        node for node in page.controls if node.role in roles and node.label.casefold() in labels
                    ]
                    if len(matches) == 1 and matches[0].enabled:
                        return window, page, matches[0]
                    if allow_ocr and not matches and time.monotonic() >= next_ocr:
                        boxes = self._ocr_finder.read_words(
                            window, deadline=deadline, desktop_size=self._provider.get_desktop_size(),
                        )
                        hits = [
                            hit for label in labels if (hit := match_ocr_target(label, boxes)) is not None
                            and " ".join(hit.text.casefold().split()) == label
                            and window.x <= hit.cx < window.x + window.width
                            and window.y <= hit.cy < window.y + window.height
                        ]
                        if len(hits) == 1 and time.monotonic() < deadline:
                            box = hits[0]
                            return window, page, PageControl(
                                box.text, "", TabControl(None, (box.x, box.y, box.width, box.height)), True,
                            )
                        next_ocr = time.monotonic() + 0.5
            time.sleep(max(0.0, min(0.15, deadline - time.monotonic())))
        return None

    def locate(self, query: str, bring_to_front: bool = True) -> TargetLocation:
        """Locate the target UI element for `query` and return exact coordinates."""
        parsed = parse_screen_query(query)
        if parsed.action == "close_tab":
            return TargetLocation(
                0, 0, "Browser tab close control", self._display_name_for_query(parsed), "close_tab",
                found=False, reason="tab_lookup_required",
                speech="Use the X on the tab label. In Chrome, closing the last tab closes the window.",
            )
        if parsed.action == "new_tab":
            return TargetLocation(
                0, 0, "New Tab control", self._display_name_for_query(parsed), "new_tab",
                found=False, reason="tab_lookup_required", speech="In Chrome, Control T opens a new tab.",
            )
        all_windows = self._window_lister()
        windows = [w for w in all_windows if w.is_normal_window]

        target_label = self._display_name_for_query(parsed)
        if parsed.action == "open":
            dock = self._find_launcher_dock(all_windows)
            if dock is not None:
                lx = round(dock.x + 30)
                ly = round(dock.y + dock.height * 0.5)
            else:
                lx, ly = 440, 1044
            return TargetLocation(
                x=lx,
                y=ly,
                description="Application Launcher",
                target_app=target_label,
                action="open",
                found=True,
                window=None,
                reason="ok",
                speech=f"Here is the Application Launcher where you can open {target_label}.",
            )

        if not windows:
            return TargetLocation(
                x=0,
                y=0,
                description=f"No open {target_label} window found",
                target_app=target_label,
                action=parsed.action,
                found=False,
                reason="no_windows",
                speech=f"I couldn't find an open {target_label.lower()} on your screen.",
            )

        matched = self._select_window(parsed, windows)
        if matched is None:
            # Tier 2 AT-SPI2 -> Tier 3 OCR lookup across screen if no specific app window matched
            if parsed.ocr_label:
                a11y_hit = self._atspi_finder.find_target(parsed.ocr_label, app_names=(), window_bounds=None, query_hint=query)
                if a11y_hit is not None:
                    return TargetLocation(
                        x=a11y_hit.cx,
                        y=a11y_hit.cy,
                        description=f"Screen: '{a11y_hit.label}'",
                        target_app="Screen",
                        action="a11y_widget",
                        found=True,
                        window=None,
                        reason="ok",
                        speech=f"Here is {a11y_hit.label} on your screen.",
                    )
                ocr_hit = self._ocr_finder.find_text(parsed.ocr_label, window=None, query_hint=query)
                if ocr_hit is not None:
                    return TargetLocation(
                        x=ocr_hit.cx,
                        y=ocr_hit.cy,
                        description=f"Screen: '{ocr_hit.text}'",
                        target_app="Screen",
                        action="ocr_text",
                        found=True,
                        window=None,
                        reason="ok",
                        speech=f"Here is {ocr_hit.text} on your screen.",
                    )
            return TargetLocation(
                x=0,
                y=0,
                description=f"{target_label} is not open",
                target_app=target_label,
                action=parsed.action,
                found=False,
                reason="not_found",
                speech=f"I couldn't find an open {target_label.lower()} on your screen.",
            )

        # If target window is minimized or behind other windows, raise it so user can click directly
        if bring_to_front and (matched.minimized or not matched.active):
            was_minimized = matched.minimized
            if self._window_raiser(matched):
                # Allow KWin/Polonium to commit stacking order and updated frameGeometry
                time.sleep(0.18 if was_minimized else 0.06)
                refreshed = self._select_window(
                    parsed, [w for w in self._window_lister() if w.is_normal_window]
                )
                if refreshed is not None:
                    matched = refreshed

        display_app = self._display_name_for_window(parsed, matched)

        # Tier 2 AT-SPI2 semantic widget lookup -> Tier 3 Tesseract OCR fallback
        if parsed.ocr_label:
            win_box = (round(matched.x), round(matched.y), round(matched.width), round(matched.height))
            a11y_hit = self._atspi_finder.find_target(
                parsed.ocr_label,
                app_names=(matched.resource_class, matched.resource_name, display_app),
                window_bounds=win_box,
                query_hint=query,
            )
            if a11y_hit is not None:
                return TargetLocation(
                    x=a11y_hit.cx,
                    y=a11y_hit.cy,
                    description=f"{display_app}: '{a11y_hit.label}'",
                    target_app=display_app,
                    action="a11y_widget",
                    found=True,
                    window=matched,
                    reason="ok",
                    speech=f"Here is {a11y_hit.label} in {display_app}.",
                )

            ocr_hit = self._ocr_finder.find_text(parsed.ocr_label, window=matched, query_hint=query)
            if ocr_hit is not None:
                return TargetLocation(
                    x=ocr_hit.cx,
                    y=ocr_hit.cy,
                    description=f"{display_app}: '{ocr_hit.text}'",
                    target_app=display_app,
                    action="ocr_text",
                    found=True,
                    window=matched,
                    reason="ok",
                    speech=f"Here is {ocr_hit.text} in {display_app}.",
                )
            # If query requested a specific label in active window (not just app name), do not click wrong spot
            if parsed.app is None:
                return TargetLocation(
                    x=0,
                    y=0,
                    description=f"'{parsed.ocr_label}' not found on screen",
                    target_app=display_app,
                    action="ocr_text",
                    found=False,
                    window=matched,
                    reason="not_found",
                    speech=f"I couldn't see {parsed.ocr_label} on your screen.",
                )

        tx, ty, elem_desc = self.compute_target_point(matched, parsed.action)
        speech = self._build_speech(parsed.action, display_app)

        return TargetLocation(
            x=tx,
            y=ty,
            description=f"{display_app}: {elem_desc}",
            target_app=display_app,
            action=parsed.action,
            found=True,
            window=matched,
            reason="ok",
            speech=speech,
        )

    def _select_window(self, parsed: ScreenQuery, windows: Sequence[WindowInfo]) -> Optional[WindowInfo]:
        """Find best matching window sorted by match strength, visibility, focus, and stack."""
        scored: List[Tuple[int, WindowInfo]] = []
        for w in windows:
            score = self._match_score(w, parsed.app, parsed.target_hint)
            if score > 0:
                scored.append((score, w))

        if not scored:
            return None

        # Exact class/app matches (score=3) strictly outrank caption-only matches (score=1)
        scored.sort(
            key=lambda item: (item[0], not item[1].minimized, item[1].active, item[1].stacking_order),
            reverse=True,
        )
        return scored[0][1]

    @classmethod
    def _window_matches(cls, window: WindowInfo, app_key: Optional[str], target_hint: Optional[str]) -> bool:
        return cls._match_score(window, app_key, target_hint) > 0

    @staticmethod
    def _match_score(window: WindowInfo, app_key: Optional[str], target_hint: Optional[str]) -> int:
        if app_key is None and target_hint is None:
            return 1

        cls_lower = window.resource_class.lower()
        name_lower = window.resource_name.lower()
        cap_lower = window.caption.lower()
        terminal_classes = APP_SIGNATURES["terminal"]["classes"]
        is_terminal_win = cls_lower in terminal_classes or name_lower in terminal_classes

        if app_key and app_key in APP_SIGNATURES:
            sig = APP_SIGNATURES[app_key]
            if cls_lower in sig["classes"] or name_lower in sig["classes"]:
                return 3
            # Prevent shell/terminal command titles (e.g. fish setting title to CLI args)
            # from hijacking queries meant for another application.
            if app_key != "terminal" and is_terminal_win:
                return 0
            if any(hint in cap_lower for hint in sig["caption_hints"]):
                return 1
            return 0

        if target_hint:
            hint_lower = target_hint.lower()
            if hint_lower in cls_lower or hint_lower in name_lower:
                return 3
            if is_terminal_win:
                return 0
            if hint_lower in cap_lower:
                return 1

        return 0

    def compute_target_point(self, window: WindowInfo, action: str) -> Tuple[int, int, str]:
        """Calculate exact screen coordinates (x, y) for an action inside `window`."""
        fx, fy, fw, fh = window.x, window.y, window.width, window.height
        tb_h = window.titlebar_height
        cls_lower = window.resource_class.lower()

        # 1. Server-side decorated windows (KDE Breeze: KWrite, Kate, Konsole, Kitty, Dolphin)
        if tb_h > 0:
            cfg_left, cfg_right = read_breeze_button_layout()
            buttons_right = self._buttons_on_right if self._buttons_on_right is not None else cfg_right
            buttons_left = self._buttons_on_left if self._buttons_on_left is not None else cfg_left
            btn_y = round(fy + tb_h * 0.5)
            edge_offset = max(12.0, tb_h * (15.0 / 28.0))
            step = max(18.0, tb_h * (24.0 / 28.0))

            # Breeze codes: X=Close, A=Maximize, I=Minimize
            if action in ("close", "maximize", "minimize"):
                code = {"close": "X", "maximize": "A", "minimize": "I"}[action]
                pos_from_left = buttons_left.find(code)
                if pos_from_left >= 0:
                    raw_x = fx + edge_offset + pos_from_left * step
                else:
                    pos_from_right = buttons_right[::-1].find(code)
                    if pos_from_right < 0:
                        pos_from_right = {"close": 0, "maximize": 1, "minimize": 2}[action]
                    raw_x = fx + fw - edge_offset - pos_from_right * step

                # Clamp safely within narrow window frames
                btn_x = max(round(fx + 6), min(round(fx + fw - 6), round(raw_x)))
                label = {"close": "Close button", "maximize": "Maximize button", "minimize": "Minimize button"}[action]
                return btn_x, btn_y, label

            if action == "save":
                # In KWrite/Kate/standard KDE apps, Toolbar 'Save' sits on toolbar row (~tb_h + 20)
                return round(fx + 82), round(fy + tb_h + 22), "Save action"

            if action == "menu":
                return round(fx + 28), round(fy + tb_h + 14), "Menu bar"

            return round(fx + fw * 0.5), round(fy + tb_h * 0.5), "Window titlebar"

        # 2. Client-side decorated windows (Chrome, Firefox, Electron, VSCode)
        is_browser = cls_lower in _BROWSER_CLASSES
        is_firefox = "firefox" in cls_lower or "librewolf" in cls_lower
        csd_y = round(fy + (22 if is_firefox else 18))

        if action == "close":
            offset_x = 22 if is_firefox else 18
            return round(fx + fw - offset_x), csd_y, "Close button"
        if action == "maximize":
            offset_x = 60 if is_firefox else 52
            return round(fx + fw - offset_x), csd_y, "Maximize button"
        if action == "minimize":
            offset_x = 97 if is_firefox else 86
            return round(fx + fw - offset_x), csd_y, "Minimize button"
        if is_browser:
            if action == "address_bar":
                return round(fx + fw * 0.45), round(fy + 56), "Address & search bar"
            if action == "refresh":
                return round(fx + 84), round(fy + 56), "Reload button"
            if action == "back":
                return round(fx + 22), round(fy + 56), "Back button"
        if action == "menu":
            return round(fx + fw - 22), round(fy + 56), "Menu button"

        return round(fx + fw * 0.5), round(fy + fh * 0.5), "Window center"

    @staticmethod
    def _find_launcher_dock(windows: Sequence[WindowInfo]) -> Optional[WindowInfo]:
        """Find bottom Plasma launcher dock holding the Application Launcher."""
        docks = [w for w in windows if w.dock and w.y > 400 and w.width >= 200]
        if not docks:
            return None
        docks.sort(key=lambda w: w.y, reverse=True)
        return docks[0]

    @staticmethod
    def _display_name_for_query(parsed: ScreenQuery) -> str:
        if parsed.app and parsed.app in APP_SIGNATURES:
            return APP_SIGNATURES[parsed.app]["display"]
        if parsed.target_hint:
            return parsed.target_hint.title()
        return "window"

    @staticmethod
    def _display_name_for_window(parsed: ScreenQuery, window: WindowInfo) -> str:
        if parsed.app and parsed.app in APP_SIGNATURES:
            return APP_SIGNATURES[parsed.app]["display"]
        if window.caption:
            short = window.caption.split("—")[-1].strip()
            if short:
                return short
        return window.resource_class or "Window"

    @staticmethod
    def _build_speech(action: str, app_name: str) -> str:
        if action == "close":
            return f"Here is where you click to close {app_name}."
        if action == "minimize":
            return f"Here is where you click to minimize {app_name}."
        if action == "maximize":
            return f"Here is where you click to maximize {app_name}."
        if action == "save":
            return f"Here is where you click to save in {app_name}."
        if action == "address_bar":
            return f"Here is the search bar in {app_name}."
        if action == "new_tab":
            return f"Here is where you open a new tab in {app_name}."
        if action == "close_tab":
            return f"Here is where you close the tab in {app_name}."
        if action == "menu":
            return f"Here is the menu in {app_name}."
        return f"Here is {app_name}."
