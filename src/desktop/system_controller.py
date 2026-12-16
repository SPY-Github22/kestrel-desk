"""Universal Desktop, Application, Window, and KDE System Controller for Mini Alexa.

Provides zero-LLM, CPU-only (< 20 ms) desktop superpowers on KDE Plasma Wayland:
- Dynamic `.desktop` app indexing & launching (any installed GUI app)
- KWin window actions (focus, minimize, maximize, restore, snap left/right, close)
- Display brightness & Night Light controls via KDE PowerDevil / KWin D-Bus
- Battery status, system resource stats, date/time, screen lock, & screenshots
"""

from __future__ import annotations

import configparser
import datetime
import difflib
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from src.core.web_targets import chrome_url
from src.vision.screen_locator import APP_SIGNATURES, KWinWindowProvider, ScreenLocator, ScreenQuery, WindowInfo

logger = logging.getLogger(__name__)


@dataclass
class DesktopAppEntry:
    """Indexed desktop application entry parsed from a `.desktop` file."""

    desktop_id: str
    name: str
    exec_cmd: str
    generic_name: str = ""
    keywords: Tuple[str, ...] = ()


@dataclass(frozen=True)
class SavedNetworkTarget:
    radio: str
    identifier: str
    name: str
    ssid: str = ""


_WIFI_TYPES = ("802-11-wireless", "wifi")
_UUID_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
_BLUETOOTH_ADDRESS_RE = r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}"


CURATED_DESKTOP_ALIASES: Dict[str, Tuple[str, ...]] = {
    "notepad": ("org.kde.kwrite", "kwrite", "org.kde.kate", "kate", "gedit"),
    "text editor": ("org.kde.kwrite", "kwrite", "org.kde.kate", "kate"),
    "editor": ("org.kde.kwrite", "kwrite", "org.kde.kate", "kate"),
    "browser": ("firefox", "google-chrome", "chromium"),
    "firefox": ("firefox", "firefox-esr", "org.mozilla.firefox"),
    "chrome": ("google-chrome", "chromium", "chromium-browser"),
    "google chrome": ("google-chrome", "chromium"),
    "files": ("org.kde.dolphin", "dolphin", "org.gnome.Nautilus", "thunar"),
    "file manager": ("org.kde.dolphin", "dolphin", "thunar"),
    "dolphin": ("org.kde.dolphin", "dolphin"),
    "terminal": ("kitty", "org.kde.konsole", "konsole", "alacritty"),
    "kitty": ("kitty",),
    "konsole": ("org.kde.konsole", "konsole"),
    "calculator": ("org.kde.kcalc", "kcalc", "org.gnome.Calculator"),
    "settings": ("systemsettings", "org.kde.systemsettings"),
    "system settings": ("systemsettings", "org.kde.systemsettings"),
    "vscode": ("code", "code-oss", "vscodium"),
    "vs code": ("code", "code-oss", "vscodium"),
    "spotify": ("spotify", "spotify-launcher"),
}

# Explicit safe GUI binary allowlist when no `.desktop` entry is found.
# Prevents arbitrary non-GUI CLI tools (`rm`, `bash`, `reboot`, `poweroff`) from executing.
_SAFE_GUI_FALLBACK_BINS = frozenset({
    "firefox",
    "google-chrome",
    "chromium",
    "kwrite",
    "kate",
    "gedit",
    "mousepad",
    "kitty",
    "konsole",
    "alacritty",
    "dolphin",
    "kcalc",
    "systemsettings",
    "code",
    "vscodium",
    "spotify",
    "vlc",
    "obsidian",
    "discord",
    "thunderbird",
    "gimp",
    "pavucontrol",
})

# Never allow fuzzy/substring resolution or unconfirmed `open_app` to trigger system power entries.
_POWER_DESTRUCTIVE_DESKTOP_RE = re.compile(
    r"\b(?:shut\s*down|power\s*off|reboot|restart|hibernate|suspend|log\s*out|logout)\b",
    re.IGNORECASE,
)


def index_desktop_applications(search_dirs: Optional[List[str]] = None) -> Dict[str, DesktopAppEntry]:
    """Scan standard `.desktop` application directories into a lowercase lookup index."""
    dirs = (
        search_dirs
        if search_dirs is not None
        else [
            os.path.expanduser("~/.local/share/applications"),
            "/usr/share/applications",
            "/usr/local/share/applications",
        ]
    )
    index: Dict[str, DesktopAppEntry] = {}

    for d in dirs:
        if not os.path.isdir(d):
            continue
        try:
            filenames = sorted(os.listdir(d))
        except OSError:
            continue

        for fname in filenames:
            if not fname.endswith(".desktop"):
                continue
            full_path = os.path.join(d, fname)
            if not os.path.isfile(full_path):
                continue

            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read(full_path, encoding="utf-8")
            except Exception:
                continue

            if not parser.has_section("Desktop Entry"):
                continue
            sec = parser["Desktop Entry"]
            if sec.get("Type", "").strip() != "Application":
                continue
            if sec.get("NoDisplay", "").strip().lower() == "true":
                continue
            if sec.get("Hidden", "").strip().lower() == "true":
                continue

            desktop_id = fname[:-8]  # strip '.desktop'
            name = sec.get("Name", "").strip()
            exec_cmd = sec.get("Exec", "").strip()
            if not name or not exec_cmd:
                continue

            generic_name = sec.get("GenericName", "").strip()
            kw_raw = sec.get("Keywords", "").strip()
            keywords = tuple(k.strip().lower() for k in kw_raw.split(";") if k.strip())

            entry = DesktopAppEntry(
                desktop_id=desktop_id,
                name=name,
                exec_cmd=exec_cmd,
                generic_name=generic_name,
                keywords=keywords,
            )
            index.setdefault(desktop_id.lower(), entry)
            short_id = desktop_id.split(".")[-1].lower()
            if short_id:
                index.setdefault(short_id, entry)
            index.setdefault(name.lower(), entry)
            if generic_name and len(generic_name) > 2:
                index.setdefault(generic_name.lower(), entry)

    return index


def _clean_desktop_exec(exec_line: str) -> List[str]:
    """Convert a `.desktop` Exec string into a safe subprocess argv list."""
    # Remove XDG desktop field codes (%u, %U, %f, %F, %i, %c, %k, etc.)
    cleaned = re.sub(r"%[a-zA-Z]", "", exec_line).strip()
    try:
        tokens = shlex.split(cleaned)
    except ValueError:
        tokens = cleaned.split()
    return [t for t in tokens if t]


class SystemController:
    """Executes deterministic desktop, app launch, window, and hardware commands."""

    def __init__(
        self,
        kwin_provider: Optional[KWinWindowProvider] = None,
        screen_locator: Optional[ScreenLocator] = None,
        app_dirs: Optional[List[str]] = None,
        qdbus_runner: Optional[Callable[[List[str]], Tuple[int, str]]] = None,
        popen_runner: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._provider = kwin_provider or KWinWindowProvider()
        self._locator = screen_locator or ScreenLocator(kwin_provider=self._provider)
        self._apps = index_desktop_applications(app_dirs)
        self._qdbus = qdbus_runner or self._default_qdbus
        self._popen = popen_runner or subprocess.Popen

    @staticmethod
    def _default_qdbus(args: List[str]) -> Tuple[int, str]:
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
            return proc.returncode, (proc.stdout or "").strip()
        except Exception as exc:
            logger.debug("Command %s failed: %s", args, exc)
            return 1, ""

    def list_known_app_names(self) -> List[str]:
        """Return unique searchable lowercase names for slot extraction."""
        names = set(CURATED_DESKTOP_ALIASES.keys())
        names.update(self._apps.keys())
        return sorted(names)

    # ------------------------------------------------------------------
    # Universal Application Launching
    # ------------------------------------------------------------------
    def resolve_desktop_entry(self, app_query: str) -> Optional[DesktopAppEntry]:
        """Resolve a user-spoken app name into a DesktopAppEntry."""
        q = re.sub(r"^(?:the|my|app|application)\s+", "", (app_query or "").strip().lower()).strip()
        if not q:
            return None

        # 1. Curated preference list first (e.g., notepad -> kwrite)
        if q in CURATED_DESKTOP_ALIASES:
            for candidate_id in CURATED_DESKTOP_ALIASES[q]:
                entry = self._apps.get(candidate_id.lower())
                if entry is not None:
                    return entry

        # 2. Exact desktop_id or display name match (excluding power/session actions)
        def _is_power_entry(ent: DesktopAppEntry) -> bool:
            return bool(
                _POWER_DESTRUCTIVE_DESKTOP_RE.search(f"{ent.desktop_id} {ent.name} {ent.generic_name}")
            )

        if q in self._apps and not _is_power_entry(self._apps[q]):
            return self._apps[q]

        # 3. Word-boundary substring match against indexed apps (`len >= 3` avoids 2-char prefixes like 'sh')
        if len(q) >= 3:
            pat = re.compile(rf"\b{re.escape(q)}\b")
            for key, entry in self._apps.items():
                if _is_power_entry(entry):
                    continue
                if q == entry.desktop_id.lower() or pat.search(key):
                    return entry

        # 4. Fuzzy close match for speech-to-text spelling drift (safe non-power apps only)
        if len(q) >= 4:
            safe_keys = [k for k, v in self._apps.items() if not _is_power_entry(v)]
            matches = difflib.get_close_matches(q, safe_keys, n=1, cutoff=0.65)
            if matches:
                return self._apps[matches[0]]

        return None

    def open_app(self, app_query: str) -> Tuple[bool, str]:
        """Launch any installed Linux GUI application without blocking."""
        entry = self.resolve_desktop_entry(app_query)
        if entry is not None:
            is_chrome = any(tag in entry.desktop_id.lower() for tag in ("chrome", "chromium"))
            if not is_chrome and shutil.which("gtk-launch"):
                try:
                    self._popen(
                        ["gtk-launch", f"{entry.desktop_id}.desktop"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    return True, f"Opening {entry.name}."
                except Exception as exc:
                    logger.debug("gtk-launch failed for %s: %s", entry.desktop_id, exc)

            argv = _clean_desktop_exec(entry.exec_cmd)
            if argv and shutil.which(argv[0]):
                if is_chrome and "--force-renderer-accessibility" not in argv:
                    argv = [*argv, "--force-renderer-accessibility"]
                try:
                    self._popen(
                        argv,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    return True, f"Opening {entry.name}."
                except Exception as exc:
                    logger.debug("Direct exec failed for %s: %s", argv, exc)

        # Fallback: restricted ONLY to explicit allowlisted GUI binaries on PATH
        clean_bin = (app_query or "").strip().lower().replace(" ", "")
        resolved_bin = shutil.which(clean_bin) if clean_bin in _SAFE_GUI_FALLBACK_BINS else None
        if resolved_bin:
            try:
                self._popen(
                    [resolved_bin],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return True, f"Opening {app_query.strip().title()}."
            except Exception as exc:
                logger.debug("PATH launch failed for %s: %s", resolved_bin, exc)

        return False, f"I couldn't find an installed app called {app_query}."

    def open_in_chrome(self, target: str) -> Tuple[bool, str]:
        """Launch a validated browser URL through Google Chrome."""
        url = chrome_url(target)
        if url is None:
            return False, "Please specify a website name, domain, or HTTP(S) URL."

        chrome = shutil.which("google-chrome-stable") or shutil.which("google-chrome")
        if not chrome:
            return False, "Google Chrome is not installed."
        try:
            self._popen(
                [chrome, "--force-renderer-accessibility", url],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            return False, "Could not open Google Chrome."

        return True, f"Opening {urlsplit(url).hostname} in Chrome."

    def open_app_instances(
        self,
        app_query: str,
        count: int = 1,
        stagger_sec: float = 0.15,
        wait_timeout_sec: float = 2.5,
    ) -> Tuple[bool, str, List[WindowInfo]]:
        """Launch `count` instances (clamped 1..4) and return newly spawned windows."""
        n = max(1, min(4, int(count)))
        if n == 1:
            ok, msg = self.open_app(app_query)
            return ok, msg, []

        before_ids = {
            w.internal_id
            for w in self._locator._window_lister()
            if w.is_normal_window and w.internal_id
        }

        last_msg = ""
        launched = 0
        for idx in range(n):
            ok, msg = self.open_app(app_query)
            last_msg = msg
            if not ok:
                if launched == 0:
                    return False, msg, []
                break
            launched += 1
            if idx + 1 < n and stagger_sec > 0:
                time.sleep(stagger_sec)

        parsed = self._build_window_query("focus", app_query)
        deadline = time.monotonic() + max(0.2, wait_timeout_sec)
        spawned: List[WindowInfo] = []
        while True:
            all_wins = [w for w in self._locator._window_lister() if w.is_normal_window]
            matching = [w for w in all_wins if self._locator._match_score(w, parsed.app, parsed.target_hint) > 0]
            spawned = [w for w in matching if w.internal_id not in before_ids] if before_ids else matching
            if len(spawned) >= launched or time.monotonic() >= deadline:
                break
            time.sleep(0.08)

        label = app_query.strip()
        return True, f"Opening {launched} {label} windows.", spawned[:launched]

    # ------------------------------------------------------------------
    # Window Management & Post-Action Verification (KWin D-Bus Scripting)
    # ------------------------------------------------------------------
    @staticmethod
    def _build_window_query(action: str, app_query: Optional[str]) -> ScreenQuery:
        target_app_key: Optional[str] = None
        target_hint: Optional[str] = None
        if app_query:
            clean_q = app_query.strip().lower()
            for canonical, meta in APP_SIGNATURES.items():
                if clean_q == canonical or clean_q in meta["aliases"]:
                    target_app_key = canonical
                    break
            if target_app_key is None:
                target_hint = clean_q
        return ScreenQuery(action=action, app=target_app_key, target_hint=target_hint, raw_text=app_query or "")

    def wait_for_window(
        self,
        app_query: Optional[str],
        timeout_sec: float = 2.0,
        poll_interval: float = 0.08,
        require_active: bool = True,
    ) -> Tuple[bool, Optional[WindowInfo]]:
        """Poll KWin until a matching window appears (and optionally is focused)."""
        parsed = self._build_window_query("focus", app_query)
        deadline = time.monotonic() + max(0.0, float(timeout_sec))
        raised_once = False
        last_seen: Optional[WindowInfo] = None

        while True:
            windows = [w for w in self._locator._window_lister() if w.is_normal_window]
            win = self._locator._select_window(parsed, windows) if windows else None
            if win is not None:
                last_seen = win
                if not require_active or (win.active and not win.minimized):
                    return True, win
                if not raised_once:
                    raised_once = True
                    try:
                        self._locator._window_raiser(win)
                    except Exception:
                        pass

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False, last_seen
            time.sleep(min(max(0.01, poll_interval), remaining))

    def window_action(
        self,
        action: str,
        app_query: Optional[str] = None,
        instance_index: Optional[int] = None,
        window_id: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """Execute window actions (focus, minimize, maximize, snap halves/quarters, close)."""
        windows = [w for w in self._locator._window_lister() if w.is_normal_window]
        if not windows:
            return False, "No open windows found on screen."

        parsed = self._build_window_query(action, app_query)
        win: Optional[WindowInfo] = None
        if window_id:
            for w in windows:
                if w.internal_id == window_id:
                    win = w
                    break

        if win is None and instance_index is not None:
            scored = [
                (self._locator._match_score(w, parsed.app, parsed.target_hint), w)
                for w in windows
            ]
            matches = [w for s, w in scored if s > 0]
            if matches:
                idx = max(0, min(len(matches) - 1, int(instance_index)))
                win = matches[idx]

        if win is None:
            win = self._locator._select_window(parsed, windows)
        if win is None:
            label = app_query or "that window"
            return False, f"I couldn't find an open {label}."
        return self._apply_window_action(action, parsed, win)

    def window_candidates(self, app_query: Optional[str], *, window_id: Optional[str] = None) -> list[WindowInfo]:
        """Resolve equally good live targets before asking for permission to act."""
        windows = [w for w in self._locator._window_lister()
                   if w.internal_id and w.is_normal_window and w.on_current_desktop]
        if window_id:
            return [w for w in windows if w.internal_id == window_id]
        if not app_query:
            return [w for w in windows if w.active and not w.minimized]
        parsed = self._build_window_query("focus", app_query)
        scored = []
        for window in windows:
            score = self._locator._match_score(window, parsed.app, parsed.target_hint)
            if score and window.caption.casefold() == app_query.casefold():
                score += 3
            if score:
                scored.append((score, window))
        best = max((score for score, _ in scored), default=0)
        matches = [w for score, w in scored if score == best]
        return sorted(matches, key=lambda w: (not w.active, w.minimized, -w.stacking_order, w.internal_id))

    def act_on_window(self, action: str, target: WindowInfo) -> Tuple[bool, str]:
        """Execute against the selected compositor ID and title, skipping fallback matching."""
        if not target.internal_id:
            return False, "I couldn't verify the window's identity."
        parsed = self._build_window_query(action, None)
        return self._apply_window_action(action, parsed, target, strict=True)

    def _apply_window_action(
        self, action: str, parsed: ScreenQuery, win: WindowInfo, *, strict: bool = False,
    ) -> Tuple[bool, str]:
        display_name = self._locator._display_name_for_window(parsed, win)
        ok = self._execute_kwin_window_op(win, action, strict=strict)
        if not ok:
            if strict:
                return False, "The selected window changed or closed. Ask me about it again."
            return False, f"Could not {action.replace('_', ' ')} {display_name}."

        verb_msgs = {
            "minimize": f"Minimized {display_name}.",
            "maximize": f"Maximized {display_name}.",
            "restore": f"Restored {display_name}.",
            "focus": f"Switched to {display_name}.",
            "snap_left": f"Snapped {display_name} to the left half.",
            "snap_right": f"Snapped {display_name} to the right half.",
            "snap_top_left": f"Placed {display_name} in the top-left quarter.",
            "snap_bottom_left": f"Placed {display_name} in the bottom-left quarter.",
            "snap_top_right": f"Placed {display_name} in the top-right quarter.",
            "snap_bottom_right": f"Placed {display_name} in the bottom-right quarter.",
            "close": f"Closed {display_name}.",
        }
        return True, verb_msgs.get(action, f"Updated {display_name}.")

    def split_windows_half(
        self,
        side: str,
        app_query: Optional[str] = None,
        window_ids: Sequence[str] = (),
    ) -> Tuple[bool, str]:
        """Place 2 windows of `app_query` 50/50 vertically on `left` or `right` half."""
        side_norm = "right" if str(side).lower().strip() == "right" else "left"
        windows = [w for w in self._locator._window_lister() if w.is_normal_window]
        if not windows:
            return False, "No open windows found on screen."

        parsed = self._build_window_query("focus", app_query)
        selected: List[WindowInfo] = []
        if window_ids:
            by_id = {w.internal_id: w for w in windows if w.internal_id}
            for wid in window_ids:
                if wid in by_id:
                    selected.append(by_id[wid])

        if len(selected) < 2:
            scored = [
                (self._locator._match_score(w, parsed.app, parsed.target_hint), w)
                for w in windows
            ]
            scored = [(s, w) for s, w in scored if s > 0]
            scored.sort(key=lambda item: (item[0], not item[1].minimized, item[1].stacking_order), reverse=True)
            for _, w in scored:
                if w not in selected:
                    selected.append(w)

        if not selected:
            label = app_query or "that app"
            return False, f"I couldn't find open {label} windows."

        display_name = self._locator._display_name_for_window(parsed, selected[0])
        if len(selected) == 1:
            ok = self._execute_kwin_window_op(selected[0], f"snap_{side_norm}")
            return (True, f"Snapped {display_name} to the {side_norm} half.") if ok else (False, f"Could not tile {display_name}.")

        ok1 = self._execute_kwin_window_op(selected[0], f"snap_top_{side_norm}")
        ok2 = self._execute_kwin_window_op(selected[1], f"snap_bottom_{side_norm}")
        if ok1 and ok2:
            return True, f"Tiled 2 {display_name} windows 50/50 on the {side_norm} side."
        if ok1 or ok2:
            return True, f"Tiled {display_name} on the {side_norm} side."
        return False, f"Could not tile {display_name} windows."

    def _execute_kwin_window_op(self, window: WindowInfo, action: str, *, strict: bool = False) -> bool:
        """Apply a KWin compositor script operation on a resolved WindowInfo."""
        if not window.internal_id and not window.pid:
            return False

        target_id_json = json.dumps(window.internal_id)
        target_cap_json = json.dumps(window.caption)
        op_js = self._kwin_op_snippet(action)
        if not op_js:
            return False
        by_id = f'({target_id_json} !== "" && String(w.internalId) === {target_id_json})'
        by_process = f'(w.pid === {int(window.pid)} && String(w.caption) === {target_cap_json})'
        match = f"{by_id} && {by_process}" if strict else f"{by_id} || {by_process}"

        js_code = f"""
var wins = workspace.windowList();
var found = false;
for (var i = 0; i < wins.length; i++) {{
    var w = wins[i];
    if ({match}) {{
        {op_js}
        found = true;
        break;
    }}
}}
callDBus("{self._provider.dbus_service}", "{self._provider.DBUS_PATH}", "", "report", JSON.stringify({{ok: found}}));
"""
        raw = self._provider._run_kwin_query(js_code)
        return bool(raw and '"ok":true' in raw.replace(" ", ""))

    @staticmethod
    def _kwin_op_snippet(action: str) -> str:
        if action == "minimize":
            return "w.minimized = true;"
        if action == "maximize":
            return "if (w.minimized) w.minimized = false; w.setMaximize(true, true); workspace.activeWindow = w;"
        if action in ("restore", "focus"):
            return "if (w.minimized) w.minimized = false; workspace.activeWindow = w;"
        if action == "close":
            return "w.closeWindow();"
        if action in ("snap_left", "snap_right"):
            side_x = "area.x" if action == "snap_left" else "area.x + Math.floor(area.width / 2)"
            return (
                "if (w.minimized) w.minimized = false;"
                "w.setMaximize(false, false);"
                "var area = workspace.clientArea(0, w);"
                "var halfW = Math.floor(area.width / 2);"
                f"w.frameGeometry = {{x: {side_x}, y: area.y, width: halfW, height: area.height}};"
                "workspace.activeWindow = w;"
            )
        if action in ("snap_top_left", "snap_bottom_left", "snap_top_right", "snap_bottom_right"):
            is_right = action.endswith("_right")
            is_bottom = "_bottom_" in action
            side_x = "area.x + Math.floor(area.width / 2)" if is_right else "area.x"
            side_y = "area.y + Math.floor(area.height / 2)" if is_bottom else "area.y"
            h_expr = "(area.height - Math.floor(area.height / 2))" if is_bottom else "Math.floor(area.height / 2)"
            return (
                "if (w.minimized) w.minimized = false;"
                "w.setMaximize(false, false);"
                "var area = workspace.clientArea(0, w);"
                "var halfW = Math.floor(area.width / 2);"
                f"w.frameGeometry = {{x: {side_x}, y: {side_y}, width: halfW, height: {h_expr}}};"
                "workspace.activeWindow = w;"
            )
        return ""

    # ------------------------------------------------------------------
    # Brightness & Night Light Controls
    # ------------------------------------------------------------------
    def get_brightness_percent(self) -> Optional[int]:
        """Return current display brightness as an integer percentage (0..100)."""
        rc1, cur_raw = self._qdbus(
            ["qdbus", "org.kde.org_kde_powerdevil", "/org/kde/Solid/PowerManagement/Actions/BrightnessControl", "brightness"]
        )
        rc2, max_raw = self._qdbus(
            ["qdbus", "org.kde.org_kde_powerdevil", "/org/kde/Solid/PowerManagement/Actions/BrightnessControl", "brightnessMax"]
        )
        if rc1 != 0 or rc2 != 0:
            return None
        try:
            cur = float(cur_raw)
            max_v = float(max_raw)
            if max_v <= 0:
                return None
            return max(0, min(100, round((cur / max_v) * 100.0)))
        except ValueError:
            return None

    def set_brightness_percent(self, percent: int) -> Tuple[bool, str]:
        """Set display brightness clamped cleanly between 5% and 100%."""
        pct = max(5, min(100, int(percent)))
        rc2, max_raw = self._qdbus(
            ["qdbus", "org.kde.org_kde_powerdevil", "/org/kde/Solid/PowerManagement/Actions/BrightnessControl", "brightnessMax"]
        )
        try:
            max_v = int(float(max_raw)) if rc2 == 0 and max_raw else 10000
        except ValueError:
            max_v = 10000
        target_raw = max(1, round((pct / 100.0) * max_v))
        rc, _ = self._qdbus(
            [
                "qdbus",
                "org.kde.org_kde_powerdevil",
                "/org/kde/Solid/PowerManagement/Actions/BrightnessControl",
                "setBrightness",
                str(target_raw),
            ]
        )
        if rc == 0:
            return True, f"Brightness set to {pct} percent."
        return False, "Could not adjust screen brightness."

    def adjust_brightness(self, delta_percent: int) -> Tuple[bool, str]:
        """Increase or decrease display brightness relative to current level."""
        curr = self.get_brightness_percent()
        if curr is None:
            return False, "Could not read current brightness."
        target = max(5, min(100, curr + int(delta_percent)))
        return self.set_brightness_percent(target)

    def toggle_night_light(self, enable: Optional[bool] = None) -> Tuple[bool, str]:
        """Enable, disable, or toggle KDE Night Light via kwinrc + KWin reconfigure."""
        kwinrc = os.path.expanduser("~/.config/kwinrc")
        current = True
        if os.path.exists(kwinrc):
            try:
                parser = configparser.ConfigParser(interpolation=None)
                parser.read(kwinrc, encoding="utf-8")
                if parser.has_option("NightColor", "Active"):
                    current = parser.get("NightColor", "Active").strip().lower() == "true"
            except Exception:
                pass

        new_state = (not current) if enable is None else bool(enable)
        state_str = "true" if new_state else "false"
        if shutil.which("kwriteconfig6"):
            self._qdbus(
                ["kwriteconfig6", "--file", "kwinrc", "--group", "NightColor", "--key", "Active", state_str, "--type", "bool"]
            )
            self._qdbus(["qdbus", "org.kde.KWin", "/KWin", "reconfigure"])
            return True, "Night Light turned on." if new_state else "Night Light turned off."

        return False, "Night Light configuration tool not available."

    # ------------------------------------------------------------------
    # Battery, Time, Lock Screen & Screenshot
    # ------------------------------------------------------------------
    def get_battery_status(self) -> Tuple[bool, str]:
        """Query UPower DisplayDevice battery percentage and charging status."""
        rc, out = self._qdbus(
            [
                "qdbus",
                "--system",
                "org.freedesktop.UPower",
                "/org/freedesktop/UPower/devices/DisplayDevice",
                "org.freedesktop.DBus.Properties.GetAll",
                "org.freedesktop.UPower.Device",
            ]
        )
        if rc != 0 or not out:
            return False, "Battery information is unavailable."

        pct_m = re.search(r"Percentage:\s*([0-9]+(?:\.[0-9]+)?)", out)
        state_m = re.search(r"State:\s*(\d+)", out)
        pct = round(float(pct_m.group(1))) if pct_m else None
        state_code = int(state_m.group(1)) if state_m else 0

        if pct is None:
            return False, "Could not read battery percentage."

        state_desc = {
            1: "and charging",
            2: "and discharging",
            4: "and fully charged",
            5: "on AC power",
        }.get(state_code, "")
        suffix = f" {state_desc}" if state_desc else ""
        return True, f"Battery is at {pct} percent{suffix}."

    @staticmethod
    def get_time_summary(now: Optional[datetime.datetime] = None) -> str:
        """Return spoken-friendly current local time and date."""
        dt = now or datetime.datetime.now()
        time_str = dt.strftime("%-I:%M %p")
        date_str = dt.strftime("%A, %B %-d")
        return f"It's {time_str} on {date_str}."

    def lock_screen(self) -> Tuple[bool, str]:
        """Trigger KDE/FreeDesktop session lock cleanly."""
        rc, _ = self._qdbus(["qdbus", "org.freedesktop.ScreenSaver", "/ScreenSaver", "Lock"])
        if rc == 0:
            return True, "Locking your screen."
        return False, "Could not lock the screen."

    @staticmethod
    def _run_hardware_command(args: List[str], *, timeout: float = 3.0) -> Tuple[bool, str]:
        """Use fixed argv, normalized output, and a bounded wait for desktop tools."""
        try:
            result = subprocess.run(
                args, env={**os.environ, "LC_ALL": "C"}, stdin=subprocess.DEVNULL, capture_output=True,
                encoding="utf-8", errors="replace", timeout=timeout, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False, ""
        return result.returncode == 0, result.stdout.strip()

    def system_volume(self, operation: str, percent: Optional[int] = None) -> Tuple[bool, str]:
        """Read or adjust the default PipeWire output, independently of the player."""
        sink = "@DEFAULT_AUDIO_SINK@"
        mute_arg = {"mute": "1", "unmute": "0", "toggle": "toggle"}.get(operation)
        if mute_arg is not None:
            ok, _ = self._run_hardware_command(["wpctl", "set-mute", sink, mute_arg])
            if not ok:
                return False, "Could not change system audio mute."
        elif operation in ("set", "up", "down") and percent is not None:
            amount = max(0, min(100, percent))
            suffix = {"set": "", "up": "+", "down": "-"}[operation]
            ok, _ = self._run_hardware_command(["wpctl", "set-volume", "--limit", "1.0", sink, f"{amount}%{suffix}"])
            if not ok:
                return False, "Could not change system volume."
        elif operation != "status":
            return False, "Please specify a system volume from 0 to 100 percent."

        ok, output = self._run_hardware_command(["wpctl", "get-volume", sink])
        volume = re.fullmatch(r"Volume: (\d+(?:\.\d+)?)( \[MUTED\])?", output)
        if not ok or not volume:
            return False, "Could not read the system volume."
        suffix = " and muted" if volume.group(2) else ""
        return True, f"System volume is {round(float(volume.group(1)) * 100)} percent{suffix}."

    def microphone_mute(self, operation: str) -> Tuple[bool, str]:
        """Read or change mute on the default PipeWire input."""
        source = "@DEFAULT_AUDIO_SOURCE@"
        mute_arg = {"mute": "1", "unmute": "0", "toggle": "toggle"}.get(operation)
        if mute_arg is not None:
            ok, _ = self._run_hardware_command(["wpctl", "set-mute", source, mute_arg])
            if not ok:
                return False, "Could not change microphone mute."
        elif operation != "status":
            return False, "I didn't recognize that microphone command."

        ok, output = self._run_hardware_command(["wpctl", "get-volume", source])
        if not ok or not re.fullmatch(r"Volume: \d+(?:\.\d+)?(?: \[MUTED\])?", output):
            return False, "Could not read microphone mute status."
        muted = output.endswith("[MUTED]")
        return True, "The microphone is muted." if muted else "The microphone is unmuted."

    def radio_power(self, radio: str) -> Tuple[Optional[bool], str]:
        """Read NetworkManager Wi-Fi or the default BlueZ adapter's power state."""
        if radio == "wifi":
            ok, output = self._run_hardware_command(["nmcli", "radio", "wifi"])
            state = {"enabled": True, "disabled": False}.get(output) if ok else None
            label = "Wi-Fi"
        elif radio == "bluetooth":
            ok, output = self._run_hardware_command(["bluetoothctl", "show"])
            powered = re.search(r"^\s*Powered:\s*(yes|no)\s*$", output, re.MULTILINE)
            state = powered.group(1) == "yes" if ok and powered else None
            label = "Bluetooth"
        else:
            return None, "Unknown radio."

        if state is None:
            return None, f"Could not read {label} status."
        return state, f"{label} is {'on' if state else 'off'}."

    def set_radio_power(self, radio: str, enable: bool) -> Tuple[bool, str]:
        """Apply an explicitly confirmed power setting and verify the result."""
        mode = "on" if enable else "off"
        if radio == "wifi":
            ok, _ = self._run_hardware_command(["nmcli", "radio", "wifi", mode])
            label = "Wi-Fi"
        elif radio == "bluetooth":
            ok, _ = self._run_hardware_command(["bluetoothctl", "power", mode])
            label = "Bluetooth"
        else:
            return False, "Unknown radio."
        if not ok:
            return False, f"Could not turn {label} {mode}."
        state, message = self.radio_power(radio)
        if state is enable:
            return True, message
        return False, f"Could not verify that {label} turned {mode}."

    def _wifi_profile(self, identifier: str) -> Optional[SavedNetworkTarget]:
        if not _UUID_RE.fullmatch(identifier):
            return None
        ok, output = self._run_hardware_command([
            "nmcli", "--escape", "no", "--get-values",
            "connection.type,connection.id,802-11-wireless.ssid", "connection", "show", "uuid", identifier,
        ])
        fields = output.splitlines()
        if not ok or len(fields) != 3 or fields[0] not in _WIFI_TYPES:
            return None
        _, name, ssid = fields
        if not name or not name.isprintable() or not ssid or not ssid.isprintable():
            return None
        return SavedNetworkTarget("wifi", identifier, name, ssid)

    def find_saved_network(self, radio: str, query: str) -> Tuple[Optional[SavedNetworkTarget], str]:
        """Resolve a saved profile or paired device to an unambiguous identifier."""
        candidates = []
        if radio == "wifi":
            label = "saved Wi-Fi profile"
            ok, output = self._run_hardware_command([
                "nmcli", "--terse", "--escape", "yes", "--fields", "UUID,TYPE,NAME", "connection", "show",
            ])
            for line in output.splitlines():
                fields = line.split(":", 2)
                if len(fields) == 3 and _UUID_RE.fullmatch(fields[0]) and fields[1] in _WIFI_TYPES:
                    name = re.sub(r"\\([:\\])", r"\1", fields[2])
                    candidates.append(SavedNetworkTarget(radio, fields[0], name))
        elif radio == "bluetooth":
            label = "paired Bluetooth device"
            ok, output = self._run_hardware_command(["bluetoothctl", "devices", "Paired"])
            for line in output.splitlines():
                match = re.fullmatch(rf"Device ({_BLUETOOTH_ADDRESS_RE}) (.+)", line)
                if match:
                    candidates.append(SavedNetworkTarget(radio, match.group(1).upper(), match.group(2)))
        else:
            return None, "Unknown connection type."

        if not ok:
            return None, f"Could not list {label}s."
        candidates = [target for target in candidates if target.name and target.name.isprintable()]
        query = query.strip()
        exact = [target for target in candidates if query in (target.name, target.identifier)]
        normalized = re.sub(r"[\W_]+", " ", query.casefold()).strip()
        matches = exact or [
            target for target in candidates if normalized and (
                normalized == re.sub(r"[\W_]+", " ", target.name.casefold()).strip()
                or query.casefold() == target.identifier.casefold()
            )
        ]
        if not matches:
            return None, f"I couldn't find a {label} with that name."
        if len(matches) > 1:
            return None, f"More than one {label} matches. Specify a unique name or identifier."

        target = matches[0]
        if radio == "wifi":
            profile = self._wifi_profile(target.identifier)
            if profile is None or profile.name != target.name:
                return None, "The saved Wi-Fi profile changed or became unavailable."
            target = profile
        return target, ""

    def connect_saved_network(self, target: SavedNetworkTarget) -> Tuple[bool, str]:
        """Activate a previously resolved target and verify its connection state."""
        if target.radio == "wifi":
            if self._wifi_profile(target.identifier) != target:
                return False, "The saved Wi-Fi profile changed or became unavailable. Request the connection again."
            ok, _ = self._run_hardware_command([
                "nmcli", "--wait", "10", "connection", "up", "uuid", target.identifier,
            ], timeout=11)
            verified, active = self._run_hardware_command([
                "nmcli", "--terse", "--fields", "UUID,STATE", "connection", "show", "--active",
            ])
            if verified and f"{target.identifier}:activated" in active.splitlines():
                return True, f"Connected to Wi-Fi profile {target.name}."
            label = f"Wi-Fi profile {target.name}"
        elif target.radio == "bluetooth" and re.fullmatch(_BLUETOOTH_ADDRESS_RE, target.identifier):
            info = ["bluetoothctl", "info", target.identifier]
            readable, output = self._run_hardware_command(info)
            if not readable or not re.search(r"^\s*Paired:\s*yes\s*$", output, re.MULTILINE):
                return False, "The Bluetooth device is no longer paired or available."
            ok, _ = self._run_hardware_command([
                "bluetoothctl", "--timeout", "10", "connect", target.identifier,
            ], timeout=11)
            verified, output = self._run_hardware_command(info)
            if verified and re.search(r"^\s*Connected:\s*yes\s*$", output, re.MULTILINE):
                return True, f"Connected to Bluetooth device {target.name}."
            label = f"Bluetooth device {target.name}"
        else:
            return False, "Unknown connection type."

        if ok:
            return False, f"Could not verify the connection to {label}."
        return False, f"Could not connect to {label}."

    def set_power_profile(self, profile: str) -> Tuple[bool, str]:
        """Switch system power/thermal profile via `powerprofilesctl`."""
        norm = (profile or "").strip().lower()
        mapping = {
            "power-saver": "power-saver",
            "powersaver": "power-saver",
            "power saver": "power-saver",
            "battery saver": "power-saver",
            "quiet": "power-saver",
            "balanced": "balanced",
            "normal": "balanced",
            "performance": "performance",
            "turbo": "performance",
            "max": "performance",
        }
        canonical = mapping.get(norm)
        if canonical is None:
            return False, f"Unknown power profile '{profile}'. Choose performance, balanced, or power-saver."
        if not shutil.which("powerprofilesctl"):
            return False, "Power profile control utility is not installed."
        rc, _ = self._qdbus(["powerprofilesctl", "set", canonical])
        if rc == 0:
            return True, f"Power profile set to {canonical}."
        return False, f"Could not switch power profile to {canonical}."

    def take_screenshot(self, save_dir: Optional[str] = None) -> Tuple[bool, str]:
        """Capture a full-screen PNG via Spectacle into ~/Pictures/Screenshots."""
        if not shutil.which("spectacle"):
            return False, "Spectacle screenshot utility is not installed."

        target_dir = save_dir or os.path.expanduser("~/Pictures/Screenshots")
        try:
            os.makedirs(target_dir, exist_ok=True)
        except OSError:
            target_dir = os.path.expanduser("~")

        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = os.path.join(target_dir, f"MiniAlexa_{stamp}.png")
        try:
            proc = subprocess.run(
                ["spectacle", "-f", "-b", "-n", "-o", out_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4.0,
                check=False,
            )
            if proc.returncode == 0 and os.path.exists(out_path):
                return True, f"Screenshot saved."
        except Exception as exc:
            logger.debug("Spectacle screenshot failed: %s", exc)
        return False, "Failed to take screenshot."
