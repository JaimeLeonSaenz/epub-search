# -*- mode: python ; coding: utf-8 -*-
import shutil
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

root = Path(SPECPATH)
aria2_path = shutil.which("aria2c")
binaries = []
if aria2_path:
    binaries.append((aria2_path, "."))
else:
    raise SystemExit("ERROR: aria2c.exe no encontrado en PATH.")

datas = [
    (str(root / "src" / "epub_search" / "static"), "epub_search/static"),
    (str(root / "app_icon.ico"), "."),
] + collect_data_files("webview")

hiddenimports = (
    collect_submodules("uvicorn")
    + collect_submodules("fastapi")
    + collect_submodules("starlette")
    + collect_submodules("epub_search")
    + collect_submodules("webview")
    + collect_submodules("pystray")
    + [
        "tkinter",
        "tkinter.filedialog",
        "lxml.etree",
        "lxml._elementpath",
        "bs4",
        "httpx",
        "dotenv",
        "clr",
        "pythonnet",
    ]
)

a = Analysis(
    [str(root / "launcher.py")],
    pathex=[str(root / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "IPython", "matplotlib", "numpy", "pandas"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="epub-search",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(root / "app_icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="epub-search",
)
