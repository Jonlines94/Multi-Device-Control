"""Rotating file logging shared by the GUI server and the CLI."""
from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from app import config
from app.services.redaction import RedactingFilter

_FMT = logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")


def setup_logging(log_name: str, debug_console: bool = False) -> None:
    """Attach a rotating file handler (INFO max - never DEBUG) to our loggers.

    pyatv DEBUG output can contain sensitive protocol data, so it only ever
    goes to the console, and only when explicitly requested.
    """
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    fh = RotatingFileHandler(
        config.LOG_DIR / f"{log_name}.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8"
    )
    fh.setFormatter(_FMT)
    fh.setLevel(logging.INFO)
    fh.addFilter(RedactingFilter())      # 0.9.0: nothing secret reaches the log file

    for name in ("atvfc", "destiny", "atv_test"):
        lg = logging.getLogger(name)
        lg.handlers = [h for h in lg.handlers if not isinstance(h, RotatingFileHandler)]
        lg.addHandler(fh)
        lg.setLevel(logging.INFO)
        lg.propagate = False

    py = logging.getLogger("pyatv")
    py.handlers = [h for h in py.handlers if not isinstance(h, RotatingFileHandler)]
    py.addHandler(fh)
    py.setLevel(logging.WARNING)
    py.propagate = False

    if debug_console:
        print(
            "!! --debug: pyatv DEBUG output follows on the console only.\n"
            "!! It may contain sensitive protocol data. Review before sharing.\n"
        )
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(_FMT)
        console.setLevel(logging.DEBUG)
        console.addFilter(RedactingFilter())
        py.addHandler(console)
        py.setLevel(logging.DEBUG)
