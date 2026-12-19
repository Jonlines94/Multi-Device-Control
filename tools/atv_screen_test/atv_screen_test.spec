# PyInstaller spec - Apple TV Screen Test (windowed - no console). GPL-3.0 because it bundles pymobiledevice3.
#   Windows: one-file EXE.   macOS: "Apple TV Screen Test.app" (one-folder bundle, zipped for download).
# Build from the repository root:  pyinstaller --noconfirm --clean tools/atv_screen_test/atv_screen_test.spec
# -*- mode: python ; coding: utf-8 -*-
import re
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, copy_metadata

HERE = Path(SPECPATH)
ROOT = HERE.parent.parent
MAC = sys.platform == "darwin"
VERSION = re.search(r'TOOL_VERSION = "([0-9.]+)"', (HERE / "atv_screen_test.py").read_text()).group(1)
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
datas += [(str(ROOT / "app" / "static" / "brand" / "lines-dev.ico"), ".")]
if MAC:
    hidden += ["AVFoundation", "CoreMedia", "objc", "Foundation"]

a = Analysis([str(HERE / "atv_screen_test.py")], pathex=[str(HERE)], binaries=binaries, datas=datas,
             hiddenimports=hidden, excludes=["pytest", "IPython", "matplotlib"], noarchive=False)
pyz = PYZ(a.pure)

if not MAC:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="AppleTV-Screen-Test",
              icon=str(ROOT / "app" / "static" / "brand" / "lines-dev.ico"), console=False, upx=False)
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="AppleTV-Screen-Test",
              icon=str(ROOT / "packaging" / "mac" / "AppIcon.icns"), console=False, upx=False)
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="AppleTV-Screen-Test")
    app = BUNDLE(
        coll, name="Apple TV Screen Test.app", icon=str(ROOT / "packaging" / "mac" / "AppIcon.icns"),
        bundle_identifier="uk.co.linesdevltd.atvscreentest", version=VERSION,
        info_plist={
            "CFBundleShortVersionString": VERSION, "CFBundleVersion": VERSION, "LSMinimumSystemVersion": "12.0",
            "NSHighResolutionCapable": True,
            "NSLocalNetworkUsageDescription": "The screen test pairs with and connects to an Apple TV on your network.",
            "NSBonjourServices": ["_remotepairing._tcp", "_remotepairing-manual-pairing._tcp", "_apple-mobdev2._tcp",
                                  "_remoted._tcp"],
            "NSCameraUsageDescription": "The screen test checks whether the Apple TV appears as a video source.",
        },
    )
