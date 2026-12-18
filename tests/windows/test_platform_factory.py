from unittest.mock import patch

from src import platform_factory
from src.windows.windows_desktop_controller import WindowsDesktopController
from src.windows.windows_media_controller import WindowsMediaController
from src.windows.windows_system_controller import WindowsSystemController
from src.windows.windows_vision import WindowsScreenLocator


def test_platform_factory_selects_windows_backends_on_win32():
    with patch.object(platform_factory.sys, "platform", "win32"):
        desktop = platform_factory.create_desktop_controller()
        locator = platform_factory.create_screen_locator()
        system = platform_factory.create_system_controller(locator)
        media = platform_factory.create_media_controller(system)
        hooks = platform_factory.get_windows_vision_hooks()

        assert isinstance(desktop, WindowsDesktopController)
        assert isinstance(locator, WindowsScreenLocator)
        assert isinstance(system, WindowsSystemController)
        assert isinstance(media, WindowsMediaController)
        assert callable(hooks["cursor_provider"])
        assert callable(hooks["capture_fn"])
        assert callable(hooks["qr_fn"])
