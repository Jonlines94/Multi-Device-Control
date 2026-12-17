import importlib.util
from pathlib import Path

_p = Path(__file__).resolve().parent.parent / "tools" / "atv_test.py"
_spec = importlib.util.spec_from_file_location("atv_test_cli", _p)
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)
