"""Setup and update KDE Plasma lock screen wallpaper with integrated Alexa badge.

Composites the authentic Amazon Alexa glowing emblem onto the user's
lock screen wallpaper at the top-center (x=926, y=35) and registers it
cleanly in ~/.config/kscreenlockerrc.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from PIL import Image, ImageDraw

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = PROJECT_ROOT / "assets"
ALEXA_ICON = ASSETS_DIR / "alexa.png"
OUTPUT_WALLPAPER = ASSETS_DIR / "lockscreen_alexa_wallpaper.png"
DEFAULT_BG = Path.home() / "Pictures/Screenshots/Screenshot_20260917_223020.png"


def generate_lockscreen_wallpaper(bg_path: Path = DEFAULT_BG) -> Path:
    """Composite the Alexa badge onto the wallpaper image."""
    if not bg_path.exists():
        # Fallback to dark elegant slate canvas if original screenshot is missing
        bg = Image.new("RGBA", (1920, 1080), (15, 23, 42, 255))
    else:
        bg = Image.open(bg_path).convert("RGBA")

    if bg.size != (1920, 1080):
        bg = bg.resize((1920, 1080), Image.Resampling.LANCZOS)

    if not ALEXA_ICON.exists():
        raise FileNotFoundError(f"Alexa icon missing at {ALEXA_ICON}")

    icon = Image.open(ALEXA_ICON).convert("RGBA")
    icon = icon.resize((68, 68), Image.Resampling.LANCZOS)

    # Position at top-center of the 1920x1080 screen
    icon_x = (1920 - 68) // 2
    icon_y = 35

    # Translucent rounded pill for background contrast
    draw = ImageDraw.Draw(bg)
    pad_x, pad_y = 16, 8
    draw.rounded_rectangle(
        [icon_x - pad_x, icon_y - pad_y, icon_x + 68 + pad_x, icon_y + 68 + pad_y],
        radius=24,
        fill=(15, 23, 42, 190),
        outline=(0, 202, 255, 120),
        width=2,
    )

    bg.alpha_composite(icon, (icon_x, icon_y))
    OUTPUT_WALLPAPER.parent.mkdir(parents=True, exist_ok=True)
    bg.convert("RGB").save(OUTPUT_WALLPAPER, "PNG")
    return OUTPUT_WALLPAPER


def apply_kde_lockscreen(wallpaper_path: Path) -> None:
    """Configure KDE Plasma 6 kscreenlockerrc to use this wallpaper."""
    path_str = str(wallpaper_path)
    subprocess.run(
        [
            "kwriteconfig6",
            "--file",
            "kscreenlockerrc",
            "--group",
            "Greeter",
            "--group",
            "Wallpaper",
            "--group",
            "org.kde.image",
            "--group",
            "General",
            "--key",
            "Image",
            path_str,
        ],
        check=True,
    )
    subprocess.run(
        [
            "kwriteconfig6",
            "--file",
            "kscreenlockerrc",
            "--group",
            "Greeter",
            "--group",
            "Wallpaper",
            "--group",
            "org.kde.image",
            "--group",
            "General",
            "--key",
            "PreviewImage",
            path_str,
        ],
        check=True,
    )


if __name__ == "__main__":
    wp = generate_lockscreen_wallpaper()
    apply_kde_lockscreen(wp)
    print(f"Lock screen wallpaper successfully updated with Alexa badge: {wp}")
