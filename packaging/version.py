"""Print PROJECT_VERSION from app/config.py without importing the app (used by the release workflow)."""
import re
from pathlib import Path

text = Path(__file__).resolve().parent.parent.joinpath("app", "config.py").read_text(encoding="utf-8")
print(re.search(r'PROJECT_VERSION = "([0-9.]+)"', text).group(1))
