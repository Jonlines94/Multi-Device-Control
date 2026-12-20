"""0.21.1: nothing the app starts may flash a console window on Windows (25 windows used to pop up per check)."""
import ast
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# calls that only ever run on a Mac (or are the updater's deliberately detached installer)
MAC_ONLY = {
    ("app/desktop.py", "osascript"), ("app/services/mac_airplay.py", ""), ("app/services/secrets.py", "TOOL"),
    ("app/services/updater.py", "/bin/"), ("app/services/updater.py", "/usr/bin/ditto"), ("app/services/updater.py", "flags"),
}


def calls(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("run", "Popen") \
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess":
            yield node, ast.get_source_segment(path.read_text(encoding="utf-8"), node)


def test_every_subprocess_call_hides_its_window():
    bad = []
    files = list((ROOT / "app").rglob("*.py")) + list((ROOT / "tools" / "atv_screen_bridge").glob("*.py"))
    for f in files:
        rel = f.relative_to(ROOT).as_posix()
        for node, text in calls(f):
            kws = {k.arg for k in node.keywords}
            if "creationflags" in kws or None in kws:          # explicit flags, or **kw / **NO_WINDOW
                continue
            if any(rel == p and needle in text for p, needle in MAC_ONLY):
                continue
            bad.append(f"{rel}:{node.lineno}")
    assert not bad, "subprocess calls that could flash a console window on Windows: " + ", ".join(bad)


def test_safety_net_is_installed_at_both_entry_points():
    assert "hide_child_windows()" in (ROOT / "app/desktop.py").read_text(encoding="utf-8")
    assert "hide_child_windows()" in (ROOT / "app/launcher.py").read_text(encoding="utf-8")
    assert "_hide_child_windows()" in (ROOT / "tools/atv_screen_bridge/bridge.py").read_text(encoding="utf-8")


def test_safety_net_adds_no_window_but_keeps_deliberate_choices(monkeypatch):
    from app.services import winproc
    seen = []

    class FakePopen:
        def __init__(self, *a, **kw):
            seen.append(kw.get("creationflags", 0))

    monkeypatch.setattr(winproc.sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    assert winproc.hide_child_windows() is True
    subprocess.Popen(["ping"])
    subprocess.Popen(["installer"], creationflags=0x00000008 | 0x00000200)     # DETACHED: left alone
    assert seen[0] & winproc.CREATE_NO_WINDOW
    assert not seen[1] & winproc.CREATE_NO_WINDOW
    assert winproc.hide_child_windows() is True                                # once only


def test_icacls_runs_once_per_unchanged_file(monkeypatch, tmp_path):
    from app.services import apple_tv
    runs = []
    monkeypatch.setattr(apple_tv.os, "name", "nt")
    monkeypatch.setenv("USERNAME", "avit")
    monkeypatch.setattr(apple_tv.subprocess, "run", lambda *a, **kw: runs.append(kw.get("creationflags")))
    f = tmp_path / "cert.pem"; f.write_text("x")
    for _ in range(25):
        apple_tv.protect_file(f)
    assert runs == [0x08000000]
