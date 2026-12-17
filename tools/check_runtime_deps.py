"""RELEASE GATE: prove the declared runtime dependencies are enough to start the product.

Builds a throw-away virtual environment containing ONLY requirements.txt (constrained by requirements-lock.txt),
then imports every production module and the launcher entry point inside it. Fails on any ModuleNotFoundError /
ImportError, so a package missing from the declarations is caught BEFORE a release, not on a customer's machine.

    python tools/check_runtime_deps.py            (needs network access to the package index)
"""
import os
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROBE = r'''
import importlib, os, pkgutil, sys, tempfile
T = tempfile.mkdtemp(); os.environ["ATVFC_DATA_DIR"] = T + "/d"; os.environ["ATVFC_LOG_DIR"] = T + "/l"
sys.path.insert(0, sys.argv[1])
import app, app.launcher
bad = []
for m in pkgutil.walk_packages(app.__path__, "app."):
    try:
        importlib.import_module(m.name)
    except Exception as e:                      # noqa: BLE001
        bad.append(f"{m.name}: {type(e).__name__}: {e}")
print("MODULES FAILED:" if bad else "ALL PRODUCTION MODULES IMPORT", *bad, sep="\n  ")
sys.exit(1 if bad else 0)
'''


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="atvfc-clean-") as tmp:
        env_dir = Path(tmp) / "venv"
        venv.EnvBuilder(with_pip=True, clear=True).create(env_dir)
        py = env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        r = subprocess.run([str(py), "-m", "pip", "install", "-q", "-r", str(ROOT / "requirements.txt"),
                            "-c", str(ROOT / "requirements-lock.txt")])
        if r.returncode:
            print("pip install of the declared requirements FAILED")
            return 1
        r = subprocess.run([str(py), "-c", PROBE, str(ROOT)], cwd=tmp)
        return r.returncode


if __name__ == "__main__":
    sys.exit(main())
