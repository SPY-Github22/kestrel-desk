"""OS-aware factory selecting Linux (KDE/AT-SPI/MPRIS) or Windows (Win32/UIA/SMTC) backends."""

from __future__ import annotations

import sys
from typing import Any, Callable, Optional


def is_windows() -> bool:
    return sys.platform == "win32"


def create_desktop_controller() -> Any:
    if is_windows():
        from src.windows.windows_desktop_controller import WindowsDesktopController

        return WindowsDesktopController()
    from src.desktop.desktop_controller import DesktopController

    return DesktopController()


def create_screen_locator() -> Any:
    if is_windows():
        from src.windows.windows_vision import WindowsScreenLocator

        return WindowsScreenLocator()
    from src.vision.screen_locator import ScreenLocator

    return ScreenLocator()


def create_system_controller(screen_locator: Any) -> Any:
    if is_windows():
        from src.windows.windows_system_controller import WindowsSystemController

        return WindowsSystemController(screen_locator=screen_locator)
    from src.desktop.system_controller import SystemController

    provider = getattr(screen_locator, "_provider", None)
    return SystemController(screen_locator=screen_locator, kwin_provider=provider)


def create_media_controller(system_controller: Any = None) -> Any:
    if is_windows():
        from src.windows.windows_media_controller import WindowsMediaController

        return WindowsMediaController(system_controller=system_controller)
    from src.media.spotify_controller import SpotifyController

    return SpotifyController()


def get_windows_vision_hooks() -> dict[str, Optional[Callable[..., Any]]]:
    if not is_windows():
        return {"cursor_provider": None, "capture_fn": None, "qr_fn": None}
    from src.windows.windows_vision import capture_windows_screen, get_windows_cursor_pos, scan_windows_qr

    return {
        "cursor_provider": get_windows_cursor_pos,
        "capture_fn": capture_windows_screen,
        "qr_fn": scan_windows_qr,
    }
