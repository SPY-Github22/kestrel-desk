"""On-demand laptop screen reading, targeted Q&A, QR scanning, and lightweight context tracking."""

from __future__ import annotations

import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, List, Optional, Sequence
from xml.etree import ElementTree

from src.core.tfidf import TfidfIndex, word_terms
from src.core.web_targets import assess_url_safety, extract_first_url, peek_url_redirects
from src.vision.atspi_locator import AtspiNodeBox
from src.vision.screen_locator import OcrTargetFinder, WindowInfo, window_at_point

logger = logging.getLogger(__name__)

_ERROR_RE = re.compile(
    r"\b(?:error|exception|traceback|failed|failure|fatal|denied|refused|timeout|timed out|crash|invalid|unable to|could not|not found|404|500|502|503)\b",
    re.IGNORECASE,
)
_CONTROL_ROLES = frozenset({"push button", "toggle button", "check box", "radio button", "menu item", "page tab", "link"})
_CONTAINER_ROLES = frozenset({"application", "frame", "window", "panel", "filler", "scroll pane", "document web"})
_MOTION_WINDOW_SECONDS = 1.5


@dataclass
class ScreenSnapshot:
    """Structured snapshot of the currently active desktop window."""

    app_name: str
    window_title: str
    visible_lines: List[str] = field(default_factory=list)
    key_controls: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    qr_payloads: List[str] = field(default_factory=list)
    captured_at: float = field(default_factory=time.time)
    window_id: str = ""
    links: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class PointerState:
    x: int
    y: int
    moving: bool
    speed_px_per_sec: float
    window_app: str
    window_title: str
    updated_at: float


def _dedupe_lines(lines: Sequence[str], limit: Optional[int] = None) -> List[str]:
    seen: set[str] = set()
    out: List[str] = []
    for raw in lines:
        cleaned = " ".join(str(raw).split()).strip()
        if len(cleaned) < 2:
            continue
        chars = [c for c in cleaned if not c.isspace()]
        tokens = cleaned.split()
        if sum(c.isalnum() for c in chars) / len(chars) < 0.4:
            continue
        if len(tokens) > 2 and sum(len(token) == 1 for token in tokens) > len(tokens) / 2:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if limit is not None and len(out) >= limit:
            break
    return out


def _display_payload(payload: str) -> str:
    text = "".join(" " if unicodedata.category(c) in ("Cc", "Cf") else c for c in payload)
    return " ".join(text.split())[:200]


def _ocr_image_lines(image_path: str) -> List[str]:
    """Run Tesseract plain-text OCR, auto-inverting dark-mode screenshots."""
    if not shutil.which("tesseract"):
        return []
    ocr_path = image_path
    inverted_path: Optional[str] = None
    try:
        from PIL import Image, ImageOps, ImageStat

        with Image.open(image_path) as img:
            gray = img.convert("L")
            if ImageStat.Stat(gray).mean[0] < 110.0:
                fd, inverted_path = tempfile.mkstemp(prefix="alexa-sr-inv-", suffix=".png")
                os.close(fd)
                ImageOps.invert(gray).save(inverted_path)
                ocr_path = inverted_path
    except Exception:
        pass

    try:
        res = subprocess.run(
            ["tesseract", ocr_path, "stdout", "--psm", "6"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            return _dedupe_lines(res.stdout.splitlines())
    except Exception as exc:
        logger.debug("Screen reader OCR failed: %s", exc)
    finally:
        if inverted_path:
            try:
                os.unlink(inverted_path)
            except OSError:
                pass
    return []


def _scan_qr_codes(image_path: str) -> List[str]:
    """Decode QR/barcodes locally with zbarimg if installed."""
    if not shutil.which("zbarimg"):
        return []
    try:
        res = subprocess.run(
            ["zbarimg", "--quiet", "--xml", "--nodbus", image_path],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            root = ElementTree.fromstring(res.stdout)
            payloads = [
                node.text for node in root.findall(".//{*}data")
                if node.text and node.text.strip() and not node.get("format")
            ]
            return list(dict.fromkeys(payloads))[:5]
    except Exception as exc:
        logger.debug("QR scan failed: %s", exc)
    return []


class ScreenReader:
    """Reads the active window via AT-SPI2 + cropped screenshot OCR + local QR scan."""

    def __init__(
        self,
        window_lister: Callable[[], List[WindowInfo]],
        atspi_collector: Optional[Callable[[Sequence[str]], List[AtspiNodeBox]]] = None,
        capture_fn: Optional[Callable[[str], bool]] = None,
        ocr_fn: Optional[Callable[[str], List[str]]] = None,
        qr_fn: Optional[Callable[[str], List[str]]] = None,
        cursor_provider: Optional[Callable[[], Optional[tuple[int, int]]]] = None,
        context_sampler: Optional[Callable[[], tuple[Optional[WindowInfo], Optional[tuple[int, int]], List[WindowInfo]]]] = None,
        desktop_size_provider: Optional[Callable[[], Optional[tuple[int, int]]]] = None,
        remember_link: Optional[Callable[[Optional[str], Optional[str]], None]] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window_lister = window_lister
        self._atspi_collector = atspi_collector
        self._capture_fn = capture_fn or OcrTargetFinder._default_capture_screen
        self._ocr_fn = ocr_fn or _ocr_image_lines
        self._qr_fn = qr_fn or _scan_qr_codes
        self._cursor_provider = cursor_provider
        self._context_sampler = context_sampler
        self._desktop_size_provider = desktop_size_provider
        self._remember_link = remember_link
        self._clock = clock
        self._history_lock = threading.Lock()
        self._history: Deque[ScreenSnapshot] = deque(maxlen=8)
        self._sample_lock = threading.Lock()
        self._pointer_state: Optional[PointerState] = None
        self._pointer_motion: Deque[tuple[float, float, float]] = deque()

    def recent_snapshots(self) -> List[ScreenSnapshot]:
        with self._history_lock:
            return list(self._history)

    def record_window_change(self) -> Optional[ScreenSnapshot]:
        """Sample the active window and store only transitions."""
        active = next((w for w in self._visible_windows() if w.active), None)
        return self._record_active_window(active)

    def _record_active_window(self, win: Optional[WindowInfo]) -> Optional[ScreenSnapshot]:
        if win is None or not win.is_normal_window or win.minimized or not win.on_current_desktop:
            return None
        app = win.resource_class or win.resource_name or "Desktop"
        title = win.caption or app
        with self._history_lock:
            if self._history:
                last = self._history[-1]
                if (last.app_name, last.window_title, last.window_id) == (app, title, win.internal_id):
                    return last
            snap = ScreenSnapshot(app_name=app, window_title=title, window_id=win.internal_id)
            self._history.append(snap)
            return snap

    def describe_history(self) -> tuple[bool, str]:
        self.update_pointer_state()
        history = self.recent_snapshots()
        if len(history) < 2:
            return False, "I haven't seen a previous active window yet."
        previous = history[-2]
        return True, f"Before this, you were in {previous.app_name} ({previous.window_title})."

    def _visible_windows(self) -> List[WindowInfo]:
        try:
            return [
                w for w in self._window_lister()
                if w.is_normal_window and not w.minimized and w.on_current_desktop
            ]
        except Exception as exc:
            logger.debug("ScreenReader window listing failed: %s", exc)
            return []

    def _active_window(self) -> Optional[WindowInfo]:
        windows = self._visible_windows()
        return next((w for w in windows if w.active), windows[0] if windows else None)

    def _sample_pointer(self) -> tuple[Optional[PointerState], Optional[WindowInfo]]:
        with self._sample_lock:
            if self._context_sampler is not None:
                active, point, windows = self._context_sampler()
            else:
                windows = self._visible_windows()
                active = next((w for w in windows if w.active), None)
                point = self._cursor_provider() if self._cursor_provider else None
            self._record_active_window(active)
            if point is None:
                self._pointer_state = None
                self._pointer_motion.clear()
                return None, None
            win = window_at_point(*point, windows)
            now = self._clock()
            previous = self._pointer_state
            if previous is not None:
                elapsed = now - previous.updated_at
                if 0 < elapsed <= _MOTION_WINDOW_SECONDS:
                    distance = math.hypot(point[0] - previous.x, point[1] - previous.y)
                    self._pointer_motion.append((now, distance, elapsed))
            while self._pointer_motion and now - self._pointer_motion[0][0] > _MOTION_WINDOW_SECONDS:
                self._pointer_motion.popleft()
            travelled = sum(sample[1] for sample in self._pointer_motion)
            duration = sum(sample[2] for sample in self._pointer_motion)
            app = (win.resource_class or win.resource_name) if win else ""
            self._pointer_state = PointerState(
                *point, travelled >= 25, travelled / duration if duration else 0.0,
                app, win.caption if win else "", now,
            )
            return self._pointer_state, win

    def update_pointer_state(self) -> Optional[PointerState]:
        """Update motion and active window history from a metadata-only sample."""
        return self._sample_pointer()[0]

    def describe_pointer_motion(self) -> tuple[bool, str]:
        state = self.update_pointer_state()
        if state is None:
            return False, "I couldn't get the current mouse position."
        if state.moving:
            return True, f"Your mouse moved recently at about {state.speed_px_per_sec:.0f} pixels per second."
        return True, f"Your mouse is resting near ({state.x}, {state.y})."

    def inspect_under_pointer(self, *, position_only: bool = False) -> tuple[bool, str]:
        state, win = self._sample_pointer()
        if state is None:
            return False, "I couldn't get the current mouse position."
        position = f"({state.x}, {state.y})"
        if state.moving:
            message = f"Your mouse is currently moving near {position}"
        else:
            message = f"Your mouse is at {position}"
        if win is not None:
            message += f" over {state.window_app or 'a window'}"
            if state.window_title and state.window_title != state.window_app:
                message += f" ({state.window_title})"
        if position_only:
            return True, f"{message}."

        node = min(
            (
                node for node in self._window_nodes(win)
                if node.role.lower() not in _CONTAINER_ROLES
                and node.x <= state.x < node.x + node.width
                and node.y <= state.y < node.y + node.height
            ),
            key=lambda n: n.width * n.height,
            default=None,
        )
        if node is not None:
            self._save_targets(node.url or extract_first_url(node.label) or extract_first_url(node.description))
            return True, f"{message}. Under it is {node.label}."

        lines = self._pointer_text(state)
        self._save_targets(self._first_link(lines))
        if lines:
            return True, f"{message}. Nearby text includes {' / '.join(lines[:3])}."
        return True, f"{message}. I couldn't identify an element or nearby text."

    def _pointer_text(self, state: PointerState) -> List[str]:
        x, y = state.x, state.y
        with self._screenshot((x - 180, y - 60, x + 180, y + 60), strict_crop=True) as path:
            return _dedupe_lines(self._ocr_fn(path)) if path else []

    def _window_nodes(self, win: Optional[WindowInfo]) -> List[AtspiNodeBox]:
        if self._atspi_collector is None or win is None:
            return []
        hints = [v for v in (win.resource_class, win.resource_name) if v]
        app_names = [re.sub(r"[^a-z0-9]", "", hint.casefold()) for hint in hints]
        try:
            nodes = self._atspi_collector(hints)
            visible = []
            for node in nodes:
                app = re.sub(r"[^a-z0-9]", "", node.app_name.casefold())
                if app and app_names and not any(app in hint or hint in app for hint in app_names):
                    continue
                if node.showing and win.x <= node.cx < win.x + win.width and win.y <= node.cy < win.y + win.height:
                    visible.append(node)
            return visible
        except Exception as exc:
            logger.debug("AT-SPI screen read failed: %s", exc)
            return []

    @staticmethod
    def _first_link(lines: Sequence[str]) -> Optional[str]:
        return next((target for line in lines if (target := extract_first_url(line))), None)

    def _save_targets(self, url: Optional[str] = None, qr: Optional[str] = None) -> None:
        if self._remember_link and (url or qr):
            self._remember_link(url, qr)

    @contextmanager
    def _screenshot(self, bounds: Optional[tuple[float, float, float, float]], *, strict_crop: bool = False):
        with tempfile.TemporaryDirectory(prefix="alexa-screen-") as directory:
            image_path = os.path.join(directory, "screen.png")
            if not self._capture_fn(image_path):
                yield None
                return
            crop_path = os.path.join(directory, "crop.png")
            desktop_size = self._desktop_size_provider() if bounds and self._desktop_size_provider else None
            if bounds and self._crop(image_path, crop_path, bounds, desktop_size):
                yield crop_path
            else:
                yield None if strict_crop else image_path

    @staticmethod
    def _crop(
        image_path: str, out_path: str, bounds: tuple[float, float, float, float],
        desktop_size: Optional[tuple[int, int]],
    ) -> bool:
        try:
            from PIL import Image

            with Image.open(image_path) as img:
                left, top, right, bottom = bounds
                if desktop_size:
                    # KWin reports logical coordinates. Spectacle can save a scaled image.
                    x_scale = img.width / desktop_size[0]
                    y_scale = img.height / desktop_size[1]
                    left, right = left * x_scale, right * x_scale
                    top, bottom = top * y_scale, bottom * y_scale
                left, top, right, bottom = map(round, (left, top, right, bottom))
                box = (max(0, left), max(0, top), min(img.width, right), min(img.height, bottom))
                if box[2] <= box[0] or box[3] <= box[1]:
                    return False
                img.crop(box).save(out_path)
                return True
        except (OSError, ValueError, ImportError):
            return False

    @staticmethod
    def _window_bounds(win: WindowInfo) -> tuple[float, float, float, float]:
        right, bottom = win.x + win.width, win.y + win.height
        client_right, client_bottom = win.client_x + win.client_width, win.client_y + win.client_height
        if (
            win.client_width > 0 and win.client_height > 0
            and win.x <= win.client_x < client_right <= right
            and win.y <= win.client_y < client_bottom <= bottom
        ):
            return win.client_x, win.client_y, client_right, client_bottom
        return win.x, win.y, right, bottom

    def capture_snapshot(self, include_ocr: bool = True, include_qr: bool = False) -> ScreenSnapshot:
        """Capture structured context from the active window on demand."""
        win = self._active_window()
        app = (win.resource_class or win.resource_name or "Desktop") if win else "Desktop"
        title = (win.caption or app) if win else "Desktop"
        nodes = [n for n in self._window_nodes(win) if n.role.lower() not in _CONTAINER_ROLES]
        nodes.sort(key=lambda n: (n.y, n.x))
        atspi_lines = [n.label for n in nodes if n.role.lower() not in _CONTROL_ROLES]
        controls = [n.label for n in nodes if n.role.lower() in _CONTROL_ROLES]

        ocr_lines: List[str] = []
        qr_payloads: List[str] = []
        if include_ocr or include_qr or len(atspi_lines) < 3:
            with self._screenshot(self._window_bounds(win) if win else None) as path:
                if path and (include_ocr or len(atspi_lines) < 3):
                    ocr_lines = self._ocr_fn(path)
                if path and include_qr:
                    qr_payloads = self._qr_fn(path)

        # OCR preserves screen order. Include accessible labels that OCR missed afterwards.
        lines = _dedupe_lines([*ocr_lines, *atspi_lines])
        link = self._first_link([*lines, *controls])
        links = list(dict.fromkeys(node.url for node in nodes if node.url))
        if link and link not in links:
            links.insert(0, link)
        self._save_targets(links[0] if links else None, qr_payloads[0] if qr_payloads else None)
        return ScreenSnapshot(
            app_name=app,
            window_title=title,
            visible_lines=lines,
            key_controls=_dedupe_lines(controls, limit=12),
            errors=[line for line in lines if _ERROR_RE.search(line)][:6],
            qr_payloads=qr_payloads,
            window_id=win.internal_id if win else "",
            links=links,
        )

    def answer_question(
        self, question: str, web_search: Optional[Any] = None, *,
        mode: str = "generic", snapshot: Optional[ScreenSnapshot] = None,
    ) -> tuple[bool, str]:
        """Answer from an on-demand or cached screen snapshot."""
        q = (question or "").strip().casefold()
        wants_qr = mode == "recognize" or bool(re.search(r"\b(?:qr|barcode)\b", q))
        wants_lookup = bool(re.search(r"\b(?:look up|lookup|search(?: for)?)\b", q))
        snap = snapshot or self.capture_snapshot(include_qr=wants_qr or wants_lookup)
        orientation = f"You're in {snap.app_name} ({snap.window_title})."

        if wants_qr:
            if snap.qr_payloads:
                payload = snap.qr_payloads[0]
                safety = assess_url_safety(payload).summary()
                return True, f"Scanned QR code ({_display_payload(payload)}). {safety}"
            return False, f"I couldn't find a QR code in {snap.app_name} ({snap.window_title})."

        if wants_lookup and web_search is not None:
            lookup_term = (
                snap.qr_payloads[0] if snap.qr_payloads else
                next(iter(snap.errors or snap.visible_lines), snap.window_title)
            )
            ok, answer = web_search.answer_query(lookup_term)
            if ok:
                return True, answer

        if mode == "full":
            return True, f"{orientation}\n" + ("\n".join(snap.visible_lines) or "I couldn't read any text.")

        if re.search(r"\b(?:errors?|warnings?|fail(?:ures?|ed)?|bugs?|exceptions?|wrong)\b", q):
            if snap.errors:
                return True, f"In {snap.app_name}, I see {' / '.join(snap.errors[:2])}"
            return True, f"I don't see an error message in {snap.app_name} ({snap.window_title})."

        if mode == "targeted" and re.search(r"\b(?:links?|urls?)\b", q):
            link = next(iter(snap.links), None) or self._first_link(snap.visible_lines)
            if link:
                self._save_targets(link)
                return True, f"I found {_display_payload(link)}. {assess_url_safety(link).summary()}"
            return False, f"I couldn't find a visible link in {snap.app_name} ({snap.window_title})."

        if mode not in ("summary", "generic") or (mode == "generic" and not re.search(r"\bscreen\b", q)):
            q_tokens = set(word_terms(q)) - {
                "whats", "is", "on", "my", "screen", "window", "say", "says", "read", "describe", "see",
                "can", "you", "tell", "me", "about", "find", "show", "please",
            }
            scored = [(len(q_tokens & set(word_terms(line))), line) for line in snap.visible_lines]
            matches = [line for score, line in sorted(scored, key=lambda item: -item[0]) if score][:3]
            if matches:
                return True, f"On {snap.app_name}, I see {' / '.join(matches)}"
            if mode == "targeted" and not wants_lookup:
                return False, f"I couldn't find that in {snap.app_name} ({snap.window_title})."

        parts = [orientation]
        if snap.errors and mode != "summary":
            parts.append(f"I see an error. {snap.errors[0]}")
        elif snap.visible_lines:
            lines = self._representative_lines(snap.visible_lines)
            parts.append("Visible text includes " + " / ".join(lines))
        if snap.key_controls:
            parts.append(f"Available controls include {', '.join(snap.key_controls[:4])}.")
        return True, " ".join(parts)

    @staticmethod
    def _representative_lines(lines: Sequence[str]) -> List[str]:
        index = TfidfIndex(lines, word_terms)
        # Rank lines by similarity to the terms on the whole screen.
        scores = index.similarity(" ".join(lines))
        best = sorted(range(len(scores)), key=lambda i: -scores[i])[:3]
        return [lines[i] for i in sorted(best)]

    def find_link(self, *, source: str = "either") -> tuple[Optional[str], str, str]:
        """Find a URL or QR payload and return its source and current window label."""
        snap = self.capture_snapshot(include_ocr=source != "qr", include_qr=source != "screen")
        label = f"{snap.app_name} ({snap.window_title})"
        if source != "screen" and snap.qr_payloads:
            return snap.qr_payloads[0], "QR code", label
        if source != "qr":
            link = next(iter(snap.links), None) or self._first_link(snap.visible_lines)
            if link:
                return link, "Link", label
            # A link may be in an unfocused window at the cursor.
            state = self.update_pointer_state()
            if state:
                link = self._first_link(self._pointer_text(state))
                self._save_targets(link)
                if link:
                    return link, "Link near the pointer", label
        return None, "", label

    def check_link_safety(
        self, question: str = "", *, inspect_redirects: bool = False, context_target: Optional[str] = None,
    ) -> tuple[bool, str]:
        """Inspect a requested link, QR code, or visible target."""
        direct = extract_first_url(question)
        target = direct or context_target
        label = ""
        if not target:
            source = "qr" if re.search(r"\bqr\b", question.casefold()) else "either"
            target, label, window = self.find_link(source=source)
            if not target:
                return False, f"I couldn't find a link or QR code in {window}."
        if direct:
            self._save_targets(direct)

        report = assess_url_safety(target)
        summary = report.summary()
        if inspect_redirects:
            summary = f"{summary} {peek_url_redirects(target)}"
        return True, f"{label} ({_display_payload(target)}). {summary}" if label else summary


class ScreenContextMonitor:
    """Poll KWin metadata at low frequency without running screen capture or OCR."""

    def __init__(self, reader: ScreenReader, *, is_locked: Callable[[], bool], interval: float = 1.0) -> None:
        self._reader = reader
        self._is_locked = is_locked
        self._interval = interval
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._poll, name="MiniAlexaScreenContext", daemon=True)
        self._thread.start()

    def _poll(self) -> None:
        while not self._stop_event.is_set():
            if not self._is_locked():
                try:
                    self._reader.update_pointer_state()
                except Exception as exc:
                    logger.debug("Screen context sample failed: %s", exc)
            if self._stop_event.wait(self._interval):
                return

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
