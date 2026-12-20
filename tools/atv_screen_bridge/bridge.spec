# PyInstaller spec - Apple TV Screen Bridge (GPL-3.0, bundles pymobiledevice3). A console program on purpose: the
# controller talks to it over stdin / stdout and starts it with no window (CREATE_NO_WINDOW on Windows).
# One-folder build (fast start: several run at once).  pyinstaller --noconfirm --clean tools/atv_screen_bridge/bridge.spec
# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, copy_metadata

HERE = Path(SPECPATH)
datas, binaries, hidden = [], [], []
for pkg in ("pymobiledevice3", "pmd_pytcp", "pytun_pmd3", "developer_disk_image", "ipsw_parser", "srptools",
            "qh3", "pyimg4", "zeroconf", "construct", "construct_typing", "opack2", "bpylist2", "hexdump", "typer",
            "typer_injector", "inquirer3", "pygments", "certifi", "remotezip2", "pykdebugparser", "av", "PIL"):
    try:
        d, b, h = collect_all(pkg)
    except Exception:
        continue
    datas += d; binaries += b; hidden += h
datas += copy_metadata("pymobiledevice3", recursive=True)
datas += [(str(HERE / "LICENSE-GPL-NOTICE.txt"), "."), (str(HERE / "bench" / "sample_4k.hevc"), "bench")]

a = Analysis([str(HERE / "bridge.py")], pathex=[str(HERE)], binaries=binaries, datas=datas,
             hiddenimports=hidden + ["fastdecode", "atvlink"],
             excludes=["pytest", "IPython", "matplotlib", "tkinter"], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="atv-screen-bridge", console=True, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="atv-screen-bridge")
