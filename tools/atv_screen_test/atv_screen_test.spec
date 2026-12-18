# PyInstaller spec - Apple TV Screen Test (one-file windowed EXE - no console). GPL-3.0 because it bundles pymobiledevice3.
# Build from the repository root:  pyinstaller --noconfirm --clean tools/atv_screen_test/atv_screen_test.spec
# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, copy_metadata

HERE = Path(SPECPATH)
datas, binaries, hidden = [], [], []
for pkg in ("pymobiledevice3", "pmd_pytcp", "pytun_pmd3", "developer_disk_image", "ipsw_parser", "srptools",
            "qh3", "pyimg4", "zeroconf", "construct", "construct_typing", "opack2", "bpylist2", "hexdump", "typer",
            "typer_injector", "inquirer3", "pygments", "certifi", "remotezip2", "pykdebugparser"):
    try:
        d, b, h = collect_all(pkg)
    except Exception:
        continue
    datas += d; binaries += b; hidden += h
# Several dependencies read their own version from package metadata at import time: ship it for all of them.
datas += copy_metadata("pymobiledevice3", recursive=True)
datas += [(str(HERE.parent.parent / "app" / "static" / "brand" / "lines-dev.ico"), ".")]

a = Analysis([str(HERE / "atv_screen_test.py")], pathex=[str(HERE)], binaries=binaries, datas=datas,
             hiddenimports=hidden, excludes=["pytest", "IPython", "matplotlib"], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="AppleTV-Screen-Test",
          icon=str(HERE.parent.parent / "app" / "static" / "brand" / "lines-dev.ico"),
          console=False, upx=False)
