# PyInstaller spec - Streaming Device Fleet Controller.
#   Windows: one-folder build, wrapped by installer.iss.
#   macOS (0.16.0): "Streaming Device Fleet Controller.app", packed as .dmg (first install) and .zip (updates).
# Build from the repository root:   pyinstaller --noconfirm packaging/fleet_controller.spec
# -*- mode: python ; coding: utf-8 -*-
import os
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).parent
EXE_NAME = "StreamingDeviceFleetController"
APP_NAME = "Streaming Device Fleet Controller"
MAC = sys.platform == "darwin"
WIN = sys.platform == "win32"
VERSION = re.search(r'PROJECT_VERSION = "([0-9.]+)"', (ROOT / "app" / "config.py").read_text(encoding="utf-8")).group(1)

datas = [
    (str(ROOT / "app" / "static"), "app/static"),
    (str(ROOT / "app" / "templates"), "app/templates"),
    (str(ROOT / "requirements.txt"), "."),          # pyatv pin shown on the status bar
    (str(ROOT / "CHANGELOG.md"), "."),              # 0.29.2: What's new after an update
]
binaries = []
hiddenimports = collect_submodules("app")         # every API/service module, incl. ones imported lazily

# pyatv loads its protocol modules dynamically and ships protobuf / plist resources.
# androidtvremote2 ships generated protobuf modules. zeroconf has compiled submodules.
# pywebview draws the window: Edge WebView2 via pythonnet/clr_loader on Windows, WebKit via PyObjC on macOS.
packages = ["pyatv", "androidtvremote2", "zeroconf", "webview"]
if WIN:
    packages += ["pythonnet", "clr_loader"]
if not MAC:
    # 0.28.0 screen reading: RapidOCR's ONNX models + config.yaml are data files; onnxruntime ships native DLLs
    packages += ["rapidocr_onnxruntime", "onnxruntime"]
for pkg in packages:
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h
hiddenimports += collect_submodules("uvicorn")
hiddenimports += ["miniaudio", "aiofiles", "httpx", "httpcore", "chacha20poly1305_reuseable", "srptools"]
if WIN:
    hiddenimports += ["clr"]
if MAC:
    hiddenimports += ["webview.platforms.cocoa", "objc", "AppKit", "Foundation", "WebKit", "Quartz", "Security",
                      "UniformTypeIdentifiers", "Vision", "CoreML"]   # Vision: 0.28.0 screen reading
datas += collect_data_files("certifi")
if MAC:
    # 0.17.0: the native "QuickTime method" helper (compiled by the release workflow with swiftc)
    helper = ROOT / "packaging" / "mac" / "build" / "atv-capture"
    if helper.is_file():
        binaries += [(str(helper), ".")]
    else:
        print("WARNING: packaging/mac/build/atv-capture not built - the Mac AirPlay screen method will be missing")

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
    icon=str(ROOT / ("packaging/mac/AppIcon.icns" if MAC else "app/static/brand/lines-dev.ico")),
    console=False,         # 0.15.0: a desktop program with its own window - no console
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name=EXE_NAME)

if MAC:
    # Every Bonjour service the controller (pyatv, androidtvremote2, the discovery code) browses for. macOS 15+
    # only lets an app see these on the local network if they are declared here AND the user allows
    # "Local Network" access (asked once, on first discovery).
    bonjour = ["_airplay._tcp", "_airport._tcp", "_appletv-v2._tcp", "_companion-link._tcp", "_device-info._tcp",
               "_hscp._tcp", "_mediaremotetv._tcp", "_raop._tcp", "_sleep-proxy._udp", "_touch-able._tcp",
               "_touch-remote._tcp", "_androidtvremote2._tcp", "_googlecast._tcp", "_remotepairing._tcp",
               "_remotepairing-manual-pairing._tcp", "_apple-mobdev2._tcp", "_remoted._tcp"]
    app = BUNDLE(
        coll,
        name=f"{APP_NAME}.app",
        icon=str(ROOT / "packaging" / "mac" / "AppIcon.icns"),
        bundle_identifier="uk.co.linesdevltd.fleetcontroller",
        version=VERSION,
        info_plist={
            "CFBundleName": APP_NAME,
            "CFBundleDisplayName": APP_NAME,
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "LSMinimumSystemVersion": "12.0",
            "NSHighResolutionCapable": True,
            "LSApplicationCategoryType": "public.app-category.utilities",
            "NSHumanReadableCopyright": "Lines Dev Ltd",
            "NSLocalNetworkUsageDescription": "The Fleet Controller finds and controls the Apple TVs and Google TVs "
                                              "on your network.",
            "NSBonjourServices": bonjour,
            # the QuickTime method: macOS treats an Apple TV screen source as a camera/microphone
            "NSCameraUsageDescription": "Shows the Apple TV's screen (the same AirPlay screen source QuickTime "
                                        "Player uses).",
            "NSMicrophoneUsageDescription": "The Apple TV's screen source carries sound; the controller does not "
                                            "record it.",
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        },
    )
