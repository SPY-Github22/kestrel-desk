"""On-demand laptop screen reading, targeted Q&A, QR scanning, and lightweight context tracking."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, List, Optional, Sequence

from src.core.tfidf import word_terms
from src.core.web_targets import assess_url_safety, extract_first_url
from src.vision.atspi_locator import AtspiNodeBox
from src.vision.screen_locator import OcrTargetFinder, WindowInfo

logger = logging.getLogger(__name__)

_ERROR_RE = re.compile(
    r"\b(?:error|exception|traceback|failed|failure|fatal|denied|refused|timeout|timed out|crash|invalid|unable to|could not|not found|404|500|502|503)\b",
    re.IGNORECASE,
)
_CONTROL_ROLES = frozenset({"push button", "toggle button", "check box", "radio button", "menu item", "page tab", "link"})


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


def _dedupe_lines(lines: Sequence[str], limit: int = 40) -> List[str]:
    seen: set[str] = set()
    out: List[str] = []
    for raw in lines:
        cleaned = " ".join(str(raw).split()).strip()
        if len(cleaned) < 2:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(cleaned)
        if len(out) >= limit:
            break
    return out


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
            return _dedupe_lines(res.stdout.splitlines(), limit=45)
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
            ["zbarimg", "--quiet", "--raw", image_path],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return _dedupe_lines(res.stdout.splitlines(), limit=5)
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
    ) -> None:
        self._window_lister = window_lister
        self._atspi_collector = atspi_collector
        self._capture_fn = capture_fn or OcrTargetFinder._default_capture_screen
        self._ocr_fn = ocr_fn or _ocr_image_lines
        self._qr_fn = qr_fn or _scan_qr_codes
        self._history_lock = threading.Lock()
        self._history: Deque[ScreenSnapshot] = deque(maxlen=8)

    def recent_snapshots(self) -> List[ScreenSnapshot]:
        with self._history_lock:
            return list(self._history)

    def record_window_change(self) -> Optional[ScreenSnapshot]:
        """Lightweight metadata-only tracking of the active window (near-zero CPU)."""
        win = self._active_window()
        if win is None:
            return None
        app = win.resource_class or win.resource_name or "Desktop"
        title = win.caption or app
        with self._history_lock:
            if self._history and self._history[-1].app_name == app and self._history[-1].window_title == title:
                return self._history[-1]
            snap = ScreenSnapshot(app_name=app, window_title=title)
            self._history.append(snap)
            return snap

    def _active_window(self) -> Optional[WindowInfo]:
        try:
            windows = [w for w in self._window_lister() if w.is_normal_window and not w.minimized]
        except Exception as exc:
            logger.debug("ScreenReader window listing failed: %s", exc)
            return None
        for win in windows:
            if win.active:
                return win
        return windows[0] if windows else None

    def capture_snapshot(self, include_ocr: bool = True, include_qr: bool = False) -> ScreenSnapshot:
        """Capture structured context for the active window."""
        win = self._active_window()
        app_name = (win.resource_class or win.resource_name or "Desktop") if win else "Desktop"
        window_title = (win.caption or app_name) if win else "Desktop"

        atspi_lines: List[str] = []
        controls: List[str] = []
        if self._atspi_collector is not None and win is not None:
            hints = [v for v in (win.resource_class, win.resource_name) if v]
            try:
                nodes = self._atspi_collector(hints)
                for node in nodes:
                    lbl = node.label
                    if not lbl:
                        continue
                    if node.role.lower() in _CONTROL_ROLES:
                        controls.append(lbl)
                    else:
                        atspi_lines.append(lbl)
            except Exception as exc:
                logger.debug("AT-SPI screen read failed: %s", exc)

        ocr_lines: List[str] = []
        qr_payloads: List[str] = []
        if include_ocr or include_qr or len(atspi_lines) < 3:
            fd, img_path = tempfile.mkstemp(prefix="alexa-screen-", suffix=".png")
            os.close(fd)
            crop_path: Optional[str] = None
            try:
                if self._capture_fn(img_path):
                    target_path = img_path
                    if win is not None and win.width > 40 and win.height > 40:
                        crop_path = self._crop_to_window(img_path, win)
                        if crop_path:
                            target_path = crop_path
                    if include_ocr or len(atspi_lines) < 3:
                        ocr_lines = self._ocr_fn(target_path)
                    if include_qr:
                        qr_payloads = self._qr_fn(target_path)
            finally:
                for p in (img_path, crop_path):
                    if p:
                        try:
                            os.unlink(p)
                        except OSError:
                            pass

        merged_lines = _dedupe_lines([*atspi_lines, *ocr_lines], limit=50)
        key_controls = _dedupe_lines(controls, limit=12)
        errors = [line for line in merged_lines if _ERROR_RE.search(line)][:6]

        snap = ScreenSnapshot(
            app_name=app_name,
            window_title=window_title,
            visible_lines=merged_lines,
            key_controls=key_controls,
            errors=errors,
            qr_payloads=qr_payloads,
        )
        with self._history_lock:
            self._history.append(snap)
        return snap

    @staticmethod
    def _crop_to_window(image_path: str, win: WindowInfo) -> Optional[str]:
        try:
            from PIL import Image

            with Image.open(image_path) as img:
                x1 = max(0, int(win.x))
                y1 = max(0, int(win.y))
                x2 = min(img.width, int(win.x + win.width))
                y2 = min(img.height, int(win.y + win.height))
                if x2 - x1 < 40 or y2 - y1 < 40:
                    return None
                fd, out_path = tempfile.mkstemp(prefix="alexa-crop-", suffix=".png")
                os.close(fd)
                img.crop((x1, y1, x2, y2)).save(out_path)
                return out_path
        except Exception:
            return None

    def answer_question(self, question: str, web_search: Optional[Any] = None) -> tuple[bool, str]:
        """Answer a user query about what is currently visible on screen."""
        q = (question or "").strip()
        q_low = q.casefold()
        wants_qr = any(k in q_low for k in ("qr", "barcode", "scan"))
        wants_lookup = any(k in q_low for k in ("look up", "lookup", "search"))
        wants_error = any(k in q_low for k in ("error", "warning", "fail", "bug", "exception", "wrong"))

        snap = self.capture_snapshot(include_ocr=True, include_qr=wants_qr or wants_lookup)

        if wants_qr and snap.qr_payloads:
            payload = snap.qr_payloads[0]
            safety = assess_url_safety(payload).summary()
            return True, f"Scanned QR code: {payload}. {safety}"

        if wants_lookup and web_search is not None:
            lookup_term = (
                snap.qr_payloads[0]
                if snap.qr_payloads
                else (snap.errors[0] if snap.errors else (snap.visible_lines[0] if snap.visible_lines else snap.window_title))
            )
            ok, answer = web_search.answer_query(lookup_term)
            if ok:
                return True, answer

        if wants_error:
            if snap.errors:
                joined = "; ".join(snap.errors[:2])
                return True, f"In {snap.app_name}, I see: {joined}"
            return True, f"I don't see an error message in {snap.app_name} ({snap.window_title})."

        # Targeted question matching against visible lines
        q_tokens = set(word_terms(q)) - {
            "what", "whats", "is", "on", "my", "the", "screen", "window", "say", "says",
            "read", "describe", "see", "can", "you", "tell", "me", "about", "this", "that",
        }
        if q_tokens and snap.visible_lines:
            scored: list[tuple[int, str]] = []
            for line in snap.visible_lines:
                overlap = len(q_tokens & set(word_terms(line)))
                if overlap > 0:
                    scored.append((overlap, line))
            scored.sort(key=lambda item: item[0], reverse=True)
            if scored:
                best = "; ".join(line for _, line in scored[:3])
                return True, f"On {snap.app_name}, I see: {best}"

        parts = [f"You're in {snap.app_name} ({snap.window_title})."]
        if snap.errors:
            parts.append(f"Notice: {snap.errors[0]}.")
        elif snap.visible_lines:
            preview = "; ".join(snap.visible_lines[:3])
            parts.append(f"Visible text: {preview}.")
        if snap.key_controls:
            parts.append(f"Controls: {', '.join(snap.key_controls[:4])}.")
        return True, " ".join(parts)

    def check_link_safety(self, question: str = "") -> tuple[bool, str]:
        """Offline, read-only safety check for a spoken URL, visible QR code, or visible link."""
        direct = extract_first_url(question)
        if direct:
            return True, assess_url_safety(direct).summary()
        snap = self.capture_snapshot(include_ocr=True, include_qr=True)
        if snap.qr_payloads:
            payload = snap.qr_payloads[0]
            return True, f"QR code ({payload}): {assess_url_safety(payload).summary()}"
        for line in snap.visible_lines:
            found = extract_first_url(line)
            if found:
                return True, f"Link ({found}): {assess_url_safety(found).summary()}"
        return False, f"I couldn't find a link or QR code in {snap.app_name} ({snap.window_title})."
