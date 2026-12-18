# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

ROOT = Path(SPECPATH).parent
datas = []
for folder in ("models", "assets"):
    p = ROOT / folder
    if p.exists():
        datas.append((str(p), folder))
cfg = ROOT / "config.json"
if cfg.exists():
    datas.append((str(cfg), "."))
tess = ROOT / "windows" / "tesseract"
if tess.exists():
    datas.append((str(tess), "tesseract"))

daemon_a = Analysis(
    [str(ROOT / "src" / "daemon.py")],
    pathex=[str(ROOT)],
    datas=datas,
    hiddenimports=["pycaw", "comtypes", "win32gui", "win32con", "win32api", "uiautomation", "winsdk", "piper"],
    noarchive=False,
)
daemon_pyz = PYZ(daemon_a.pure)
daemon_exe = EXE(
    daemon_pyz, daemon_a.scripts, [], exclude_binaries=True,
    name="KestrelDesk", console=False,
)

cli_a = Analysis(
    [str(ROOT / "src" / "cli.py")],
    pathex=[str(ROOT)],
    noarchive=False,
)
cli_pyz = PYZ(cli_a.pure)
cli_exe = EXE(
    cli_pyz, cli_a.scripts, [], exclude_binaries=True,
    name="kestrel-cli", console=True,
)

coll = COLLECT(
    daemon_exe, daemon_a.binaries, daemon_a.datas,
    cli_exe, cli_a.binaries, cli_a.datas,
    strip=False, upx=True, name="KestrelDesk",
)
