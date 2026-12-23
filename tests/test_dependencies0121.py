"""0.12.1 RUNTIME DEPENDENCY GUARD. 0.12.0 imported httpx in production code but declared it only in
requirements-dev.txt, so a source install (setup.bat) started with ModuleNotFoundError. These tests make that class of
error fail in the test run: every third-party import in app/ must be declared in requirements.txt (and pinned in the
lock file), and every production module must import."""
import ast
import importlib
import importlib.metadata as md
import pkgutil
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
OPTIONAL = {"pymobiledevice3"}          # separate GPLv3 install: must only ever be imported lazily, inside a function
LOCAL = {"app"}
# macOS-only modules (not installed on the Linux test machine): the pyobjc distribution that provides each
MAC_ONLY = {"Vision": "pyobjc-framework-vision", "Foundation": "pyobjc-framework-cocoa"}


def _norm(n: str) -> str:
    return re.sub(r"[-_.]+", "-", n).lower()


def _names(path: Path):
    out = set()
    for line in path.read_text().splitlines():
        line = line.split("#")[0].strip()
        if line and not line.startswith("-"):
            out.add(_norm(re.split(r"[=<>!~\[ ]", line)[0]))
    return out


def _imports(tree, lazy_ok):
    """(module, is_top_level) for every import in a file."""
    found = []
    for parent in ast.walk(tree):
        for node in ast.iter_child_nodes(parent):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                mods = [a.name for a in node.names] if isinstance(node, ast.Import) else ([node.module] if node.module and node.level == 0 else [])
                top = isinstance(parent, ast.Module)
                for m in mods:
                    found.append((m.split(".")[0], top))
    return found


def test_every_third_party_import_in_app_is_declared_in_requirements():
    runtime = _names(ROOT / "requirements.txt")
    dist_of = md.packages_distributions()
    stdlib = set(sys.stdlib_module_names)
    missing = []
    for f in (ROOT / "app").rglob("*.py"):
        for mod, top in _imports(ast.parse(f.read_text(encoding="utf-8")), False):
            if mod in stdlib or mod in LOCAL or mod == "__future__":
                continue
            if mod in OPTIONAL:
                assert not top, f"{f.name}: optional package {mod} must be imported lazily"
                continue
            dists = {_norm(d) for d in dist_of.get(mod, [])} or ({_norm(MAC_ONLY[mod])} if mod in MAC_ONLY else set())
            if mod == "Foundation" and "pyobjc-framework-vision" in runtime:
                continue                                  # Cocoa (Foundation) comes with Vision, and with pywebview on the Mac
            if not top and mod in MAC_ONLY and not dists & runtime:
                missing.append(f"{f.relative_to(ROOT)} imports {mod} - its pyobjc package is not in requirements.txt")
                continue
            if not dists & runtime:
                missing.append(f"{f.relative_to(ROOT)} imports {mod} (distribution {sorted(dists) or '?'}) - not in requirements.txt")
    assert missing == [], "\n".join(missing)


def test_runtime_requirements_are_pinned_in_the_lock_file_with_their_dependencies():
    lock = _names(ROOT / "requirements-lock.txt")
    for name in _names(ROOT / "requirements.txt"):
        assert name in lock, f"{name} is in requirements.txt but not pinned in requirements-lock.txt"
    # httpx pulls these in; the constrained install must be able to resolve them
    for dep in ("httpx", "httpcore", "certifi", "idna", "h11", "anyio"):
        assert dep in lock


def test_dev_requirements_do_not_carry_a_runtime_package():
    dev = _names(ROOT / "requirements-dev.txt")
    runtime = _names(ROOT / "requirements.txt")
    assert "httpx" in runtime and "httpx" not in dev      # comes in through -r requirements.txt
    assert not any(n in dev for n in runtime)


def test_every_production_module_imports():
    import app
    failed = []
    for m in pkgutil.walk_packages(app.__path__, "app."):
        try:
            importlib.import_module(m.name)
        except Exception as e:      # noqa: BLE001
            failed.append(f"{m.name}: {type(e).__name__}: {e}")
    assert failed == []
    import app.launcher, app.main   # noqa: F401,E401


def test_startup_dialog_uses_the_product_name_not_apple_tv():
    from app import config, launcher
    assert launcher.PRODUCT == config.PRODUCT_NAME.upper() == "STREAMING DEVICE FLEET CONTROLLER"
    src = (ROOT / "app/launcher.py").read_text()
    assert "could not start" in src and "APPLE TV FLEET CONTROLLER" not in src.replace('"START APPLE TV FLEET CONTROLLER.bat"', "")
    bat = (ROOT / "START APPLE TV FLEET CONTROLLER.bat").read_text()
    assert "title STREAMING DEVICE FLEET CONTROLLER" in bat and "Apple TV Fleet Controller" not in bat


def test_launcher_preflight_reports_a_missing_package_by_name(monkeypatch, capsys):
    from app import launcher
    import builtins
    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "app.main":
            raise ModuleNotFoundError("No module named 'somepkg'", name="somepkg")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake)
    monkeypatch.setattr(sys, "argv", ["launcher", "--no-browser"])
    rc = launcher.main()
    out = capsys.readouterr().out
    assert rc == 1 and "STREAMING DEVICE FLEET CONTROLLER could not start" in out and "somepkg" in out
