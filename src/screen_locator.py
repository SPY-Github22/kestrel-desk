"""Fast Screen UI Element & Window Locator for Mini Alexa.

Discovers open windows on KDE Plasma Wayland via KWin D-Bus scripting,
interprets natural visual navigation queries (e.g. "where to click to close notepad"),
and resolves exact (x, y) target click coordinates using compositor frame/client
geometry, KDE Breeze titlebar metrics, and optional AT-SPI2 fallback.
"""

from __future__ import annotations

import configparser
import json
import logging
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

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


@dataclass
class ScreenQuery:
    """Structured representation of a visual screen lookup request."""

    action: str
    app: Optional[str] = None
    target_hint: Optional[str] = None
    raw_text: str = ""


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
    ("close_tab", r"\b(?:close|shut|exit)\s+(?:the\s+|this\s+)?tab\b"),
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

    return ScreenQuery(action=action, app=matched_app, target_hint=target_hint, raw_text=query)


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

        class _KWinScriptBridge(QObject):
            _trigger_query = pyqtSignal(str)
            _trigger_raise = pyqtSignal(str)

            def __init__(self) -> None:
                super().__init__()
                self.event = threading.Event()
                self.payload: Optional[str] = None
                self.bus = QDBusConnection.sessionBus()
                self.bus.registerService(service_name)
                self.bus.registerObject(
                    KWinWindowProvider.DBUS_PATH,
                    self,
                    QDBusConnection.RegisterOption.ExportAllSlots,
                )
                self._trigger_query.connect(self._run_script_on_qt_thread, Qt.ConnectionType.QueuedConnection)
                self._trigger_raise.connect(self._run_script_on_qt_thread, Qt.ConnectionType.QueuedConnection)

            @pyqtSlot(str)
            def report(self, json_payload: str) -> None:
                self.payload = json_payload
                self.event.set()

            @pyqtSlot(str)
            def _run_script_on_qt_thread(self, script_source: str) -> None:
                self._exec_kwin_js(script_source)

            def _exec_kwin_js(self, script_source: str) -> None:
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
                    if not scripting.isValid():
                        self.event.set()
                        return
                    reply = scripting.call("loadScript", path, "minialexa_locator")
                    args = reply.arguments()
                    if not args:
                        self.event.set()
                        return
                    sid = args[0]
                    script_obj = QDBusInterface(
                        "org.kde.KWin",
                        f"/Scripting/Script{sid}",
                        "org.kde.kwin.Script",
                        self.bus,
                    )
                    script_obj.call("run")
                    script_obj.call("stop")
                except Exception as exc:
                    logger.debug("KWin scripting DBus error: %s", exc)
                    self.event.set()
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

    def list_windows(self) -> List[WindowInfo]:
        """Return all open windows from KWin with exact compositor geometries."""
        js_code = f"""
var wins = workspace.windowList();
var out = [];
for (var i = 0; i < wins.length; i++) {{
    var w = wins[i];
    out.push({{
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
        internalId: String(w.internalId || "")
    }});
}}
callDBus("{self.dbus_service}", "{self.DBUS_PATH}", "", "report", JSON.stringify(out));
"""
        raw_json = self._run_kwin_query(js_code)
        if not raw_json:
            return []

        try:
            items = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            logger.debug("Failed to parse KWin window JSON: %s", exc)
            return []

        windows: List[WindowInfo] = []
        for item in items:
            windows.append(
                WindowInfo(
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
                )
            )
        return windows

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

            from PyQt6.QtCore import QCoreApplication, QEventLoop, QTimer

            app = QCoreApplication.instance()
            is_main = threading.current_thread() is threading.main_thread()

            if is_main and app is not None:
                bridge._exec_kwin_js(script_source)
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
                bridge._trigger_query.emit(script_source)
                bridge.event.wait(timeout=self.bus_timeout_sec)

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
    ) -> None:
        self._provider = kwin_provider or KWinWindowProvider()
        self._window_lister = window_lister or self._provider.list_windows
        self._window_raiser = window_raiser or self._provider.raise_window
        self._buttons_on_right = buttons_on_right
        self._buttons_on_left = buttons_on_left

    def locate(self, query: str, bring_to_front: bool = True) -> TargetLocation:
        """Locate the target UI element for `query` and return exact coordinates."""
        parsed = parse_screen_query(query)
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
            if action == "new_tab":
                return round(fx + min(fw - 140, 290)), csd_y, "New tab button"
            if action == "close_tab":
                return round(fx + 215), csd_y, "Close tab button"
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
