# PyInstaller spec - Streaming Device Fleet Controller (one-folder build, wrapped by installer.iss).
# Build from the repository root:   pyinstaller --noconfirm packaging/fleet_controller.spec
# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
EXE_NAME = "StreamingDeviceFleetController"

datas = [
    (str(ROOT / "app" / "static"), "app/static"),
    (str(ROOT / "app" / "templates"), "app/templates"),
    (str(ROOT / "requirements.txt"), "."),          # pyatv pin shown on the status bar
]
binaries = []
hiddenimports = collect_submodules("app")         # every API/service module, incl. ones imported lazily

# pyatv loads its protocol modules dynamically and ships protobuf / plist resources.
# androidtvremote2 ships generated protobuf modules. zeroconf has compiled submodules.
# pywebview (window) + pythonnet / clr_loader (Edge WebView2 bridge) ship DLLs and JS resources.
for pkg in ("pyatv", "androidtvremote2", "zeroconf", "webview", "pythonnet", "clr_loader"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h
hiddenimports += collect_submodules("uvicorn")
hiddenimports += ["clr", "miniaudio", "aiofiles", "httpx", "httpcore", "chacha20poly1305_reuseable", "srptools"]
datas += collect_data_files("certifi")

a = Analysis(
    [str(ROOT / "packaging" / "entry.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "tests", "tools", "PyQt5", "PyQt6", "PySide2", "PySide6", "gi", "cefpython3"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=EXE_NAME,
    icon=str(ROOT / "app" / "static" / "brand" / "lines-dev.ico"),
    console=False,         # 0.15.0: a desktop program with its own window - no console
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name=EXE_NAME)
