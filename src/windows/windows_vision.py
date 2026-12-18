"""Windows 3-Tier Screen Vision: Win32 Geometry, UI Automation, and OCR/QR."""

from __future__ import annotations

import logging
import os
from typing import Callable, List, Optional, Sequence, Tuple

from src.vision.atspi_locator import AtspiNodeBox, select_best_atspi_node
from src.vision.browser_tabs import BrowserTab, BrowserTabStrip, TabControl
from src.vision.screen_locator import TargetLocation, WindowInfo, parse_screen_query

logger = logging.getLogger(__name__)


def capture_windows_screen(out_path: str) -> bool:
    """Capture the Windows desktop to `out_path` using PIL.ImageGrab or mss."""
    try:
        from PIL import ImageGrab

        ImageGrab.grab(all_screens=True).save(out_path)
        return True
    except Exception:
        try:
            import mss

            with mss.mss() as sct:
                sct.shot(mon=-1, output=out_path)
            return True
        except Exception as exc:
            logger.debug("Windows screen capture failed: %s", exc)
            return False


def scan_windows_qr(image_path: str) -> List[str]:
    """Decode QR/barcodes offline from an image using pyzbar if available."""
    try:
        from PIL import Image
        from pyzbar.pyzbar import decode

        with Image.open(image_path) as img:
            return [obj.data.decode("utf-8", errors="replace").strip() for obj in decode(img) if obj.data]
    except Exception:
        return []


def get_windows_cursor_pos() -> Optional[Tuple[int, int]]:
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        pt = wintypes.POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
    except Exception:
        pass
    return None


def list_windows_win32() -> List[WindowInfo]:
    """Enumerate visible top-level Windows windows with exact compositor bounds."""
    if os.name != "nt":
        return []
    try:
        import win32gui
        import win32process
    except ImportError:
        return []

    fg = win32gui.GetForegroundWindow()
    results: List[WindowInfo] = []

    def _enum(hwnd: int, _ctx) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title:
            return
        cls = (win32gui.GetClassName(hwnd) or "").strip()
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        w, h = max(0, right - left), max(0, bottom - top)
        if w < 40 or h < 40:
            return
        minimized = bool(win32gui.IsIconic(hwnd))
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        results.append(
            WindowInfo(
                caption=title,
                resource_name=cls,
                resource_class=cls,
                x=left,
                y=top,
                width=w,
                height=h,
                client_x=left,
                client_y=top,
                client_width=w,
                client_height=h,
                minimized=minimized,
                active=(hwnd == fg),
                pid=int(pid),
                internal_id=str(hwnd),
            )
        )

    win32gui.EnumWindows(_enum, None)
    return results


def collect_uia_nodes(app_hints: Sequence[str] = ()) -> List[AtspiNodeBox]:
    """Collect visible UI Automation nodes on Windows into AtspiNodeBox format."""
    if os.name != "nt":
        return []
    try:
        import uiautomation as auto
    except ImportError:
        return []

    nodes: List[AtspiNodeBox] = []
    try:
        root = auto.GetForegroundControl() or auto.GetRootControl()
        queue = [root]
        visited = 0
        while queue and visited < 350:
            ctrl = queue.pop(0)
            visited += 1
            rect = ctrl.BoundingRectangle
            if rect and rect.width() > 2 and rect.height() > 2:
                nodes.append(
                    AtspiNodeBox(
                        name=(ctrl.Name or "").strip(),
                        description="",
                        role=(ctrl.ControlTypeName or "").replace("Control", "").lower().strip(),
                        x=int(rect.left),
                        y=int(rect.top),
                        width=int(rect.width()),
                        height=int(rect.height()),
                        showing=not bool(ctrl.IsOffscreen),
                        enabled=bool(ctrl.IsEnabled),
                        app_name=" ".join(app_hints),
                    )
                )
            for child in (ctrl.GetChildren() or [])[:60]:
                queue.append(child)
    except Exception as exc:
        logger.debug("UIAutomation walk failed: %s", exc)
    return nodes


class WindowsScreenLocator:
    """Windows drop-in replacement for ScreenLocator (Win32 + UIA + OCR)."""

    def __init__(
        self,
        window_lister: Optional[Callable[[], List[WindowInfo]]] = None,
        uia_collector: Optional[Callable[[Sequence[str]], List[AtspiNodeBox]]] = None,
    ) -> None:
        self._window_lister = window_lister or list_windows_win32
        self._uia_collector = uia_collector or collect_uia_nodes
        self._atspi_finder = type("_UiaShim", (), {"_collect_live_nodes": staticmethod(self._uia_collector)})()

    def chrome_window(self, *, raise_if_unique: bool = False, resume_from_terminal: str = "") -> Optional[WindowInfo]:
        for win in self._window_lister():
            hay = f"{win.resource_class} {win.caption}".lower()
            if "chrome" in hay and not win.minimized:
                return win
        return None

    def read_chrome_tabs(self, window: WindowInfo) -> Optional[BrowserTabStrip]:
        nodes = self._uia_collector(("chrome",))
        tabs: List[BrowserTab] = []
        for idx, node in enumerate(nodes):
            if "tab" in node.role and node.name:
                tabs.append(
                    BrowserTab(
                        identity=str(idx),
                        title=node.name,
                        selected=False,
                        control=TabControl(node=None, box=(node.x, node.y, node.width, node.height)),
                    )
                )
        if not tabs:
            return None
        return BrowserTabStrip(tabs=tuple(tabs))

    def locate(self, query: str, bring_to_front: bool = True) -> TargetLocation:
        parsed = parse_screen_query(query)
        windows = self._window_lister()
        hints = (parsed.app,) if parsed.app else ()
        nodes = self._uia_collector(hints)
        hint = parsed.target_hint or parsed.ocr_label or parsed.action
        if hint:
            best = select_best_atspi_node(hint, nodes)
            if best is not None:
                return TargetLocation(
                    x=best.cx,
                    y=best.cy,
                    description=best.label,
                    target_app=parsed.app or best.app_name or "Windows",
                    action=parsed.action,
                    found=True,
                    reason="uia",
                    speech=f"Here is {best.label}.",
                )
        for win in windows:
            hay = f"{win.resource_class} {win.caption}".casefold()
            if parsed.app and parsed.app.casefold() in hay:
                cx, cy = win.x + win.width // 2, win.y + win.height // 2
                return TargetLocation(
                    x=cx,
                    y=cy,
                    description=win.caption,
                    target_app=parsed.app,
                    action=parsed.action,
                    found=True,
                    window=win,
                    reason="win32",
                    speech=f"Here is {win.caption}.",
                )
        return TargetLocation(
            x=0, y=0, description="", target_app=parsed.app or "", action=parsed.action,
            found=False, reason="not_found", speech="I couldn't find that on your screen.",
        )
