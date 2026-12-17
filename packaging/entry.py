"""PyInstaller entry point for StreamingDeviceFleetController.exe (same as `python -m app.launcher`)."""
import sys

from app.launcher import run

if __name__ == "__main__":
    sys.exit(run())
